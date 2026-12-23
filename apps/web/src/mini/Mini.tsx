/**
 * The Telegram Mini App. It is a second shell over the web app's screens, so both clients
 * apply the same rules: booking, ordering, RSVP, approvals and the assistant are the web
 * components. Only the sign-in, navigation and the two short lists are specific to it.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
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
  if (state === "auth") return <Loading />;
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
    <div className="mini-app stack">
      <div className="notice bad" role="alert">{message}</div>
      {onRetry ? <Button variant="primary" onClick={onRetry}>{t("mini.retry")}</Button> : null}
      <LanguageSelect />
    </div>
  );
}

function MiniSession() {
  const { t } = useI18n();
  const auth = useAuthState();
  if (auth.status === "loading") return <Loading />;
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
  const tabs = ([
    { to: "/events", label: t("nav.events"), show: events },
    { to: "/food", label: t("mini.food"), show: food },
    { to: "/bookings", label: t("mini.bookings"), show: booking },
    { to: "/finance", label: t("nav.finance"), show: finance },
    { to: "/activity", label: t("mini.inbox"), show: true },
    { to: "/ai", label: t("mini.ai"), show: true },
  ]).filter((x) => x.show);
  const home = tabs[0].to;
  return (
    <div className="mini-app">
      <header className="row between">
        {s.me.memberships.length > 1 ? (
          <select aria-label={t("nav.organization")} value={s.orgId ?? ""}
            onChange={(e) => { s.switchOrg(e.target.value); void navigate("/activity", { replace: true }); }}>
            {s.me.memberships.map((m) => <option key={m.organization_id} value={m.organization_id}>{m.organization_name}</option>)}
          </select>
        ) : <strong>{s.organization?.name}</strong>}
        <LanguageSelect />
      </header>
      <main>
        {back ? <Button variant="ghost" onClick={back}>← {t("common.back")}</Button> : null}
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
      <nav className="mini-nav" aria-label={t("mini.sections")} style={{ gridTemplateColumns: `repeat(${tabs.length}, 1fr)` }}>
        {tabs.map((x) => (
          <button key={x.to} type="button" aria-current={pathname.startsWith(x.to) ? "page" : undefined}
            onClick={() => void navigate(x.to)}>{x.label}</button>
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
    <Card title={t("mini.upcomingEvents")}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="list">
            {rows.map((e) => (
              <li key={e.id} className="row between">
                <span>
                  <Link to={`/events/${e.id}`}><strong>{e.title}</strong></Link><br />
                  <span className="small muted"><TimeRange start={e.starts_at} end={e.ends_at} /></span>
                </span>
                <Badge value={e.status} />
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
    <Card title={t("mini.openFood")}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="list">
            {rows.map((f) => (
              <li key={f.id}>
                <Link to={`/food/${f.id}`}><strong>{f.title}</strong></Link><br />
                <span className="small muted">{t("food.deadline")}: <DateTime iso={f.deadline_at} /></span>
              </li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}
