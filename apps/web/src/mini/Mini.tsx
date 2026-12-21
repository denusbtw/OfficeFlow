import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
import { ApiError, errorMessage, get, post } from "../api/client";
import type { Booking, EventT, FoodSession, Page, ParticipantsPage, Resource } from "../api/types";
import { SessionProvider, useAuthState, useSession } from "../app/session";
import { useI18n } from "../i18n";
import type { MessageKey } from "../i18n/en";
import { Assistant } from "../pages/ai/Assistant";
import { MyOrderEditor } from "../pages/food/Food";
import { DateTime, TimeRange } from "../ui/format";
import { Badge, Button, Card, ErrorState, Loading, Query, useToast } from "../ui/ui";

interface TelegramWebApp {
  initData: string;
  ready: () => void;
  expand: () => void;
  BackButton?: { show: () => void; hide: () => void; onClick: (f: () => void) => void; offClick: (f: () => void) => void };
}

export function telegramWebApp(): TelegramWebApp | null {
  const tg = (window as unknown as { Telegram?: { WebApp?: TelegramWebApp } }).Telegram?.WebApp;
  return tg && tg.initData ? tg : null;
}

const LINK_ERROR_KEYS: Record<string, MessageKey> = {
  telegram_not_linked: "mini.notLinked",
  invalid_init_data: "mini.invalidInitData",
  init_data_replayed: "mini.replayed",
};

/** Signs in with Telegram's signed initData, then shows the mini app. */
export function MiniApp({ initData }: { initData: string | null }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const [state, setState] = useState<"auth" | "ready" | { error: string }>(
    initData ? "auth" : { error: t("mini.openFromBot") },
  );
  useEffect(() => {
    if (!initData) return;
    let live = true;
    post("auth/telegram/mini-app", { init_data: initData }, { org: false })
      .then(async () => {
        await qc.invalidateQueries({ queryKey: ["me"] });
        if (live) setState("ready");
      })
      .catch((e) => {
        if (live) {
          const key = e instanceof ApiError ? LINK_ERROR_KEYS[e.code] : undefined;
          setState({ error: key ? t(key) : errorMessage(e) });
        }
      });
    return () => { live = false; };
  }, [initData, qc, t]);
  if (state === "auth") return <Loading />;
  if (typeof state === "object") return <div className="mini-app"><div className="notice bad" role="alert">{state.error}</div></div>;
  return <MiniSession />;
}

function MiniSession() {
  const { t } = useI18n();
  const auth = useAuthState();
  if (auth.status === "loading") return <Loading />;
  if (auth.status === "anonymous") return <div className="mini-app"><div className="notice bad" role="alert">{t("mini.sessionEnded")}</div></div>;
  if (!auth.session.orgId) return <div className="mini-app"><div className="notice">{t("mini.noOrg")}</div></div>;
  return <SessionProvider session={auth.session}><MiniShell /></SessionProvider>;
}

type MiniTab = "events" | "food" | "bookings" | "ai";

export function MiniShell() {
  const { t } = useI18n();
  const s = useSession();
  const tabs = ([
    { id: "events", label: t("nav.events"), show: s.moduleOn("events") },
    { id: "food", label: t("nav.food"), show: s.moduleOn("food") },
    { id: "bookings", label: t("mini.myBookings"), show: s.moduleOn("booking") },
    { id: "ai", label: t("nav.ai"), show: true },
  ] as { id: MiniTab; label: string; show: boolean }[]).filter((x) => x.show);
  const [tab, setTab] = useState<MiniTab>(tabs[0].id);
  return (
    <div className="mini-app">
      <header className="row between"><strong>{s.organization?.name}</strong><span className="muted small">{s.me.user.full_name}</span></header>
      <main>
        {tab === "events" ? <MiniEvents /> : null}
        {tab === "food" ? <MiniFood /> : null}
        {tab === "bookings" ? <MiniBookings /> : null}
        {tab === "ai" ? <Assistant /> : null}
      </main>
      <nav className="mini-nav" aria-label={t("mini.sections")} style={{ gridTemplateColumns: `repeat(${tabs.length}, 1fr)` }}>
        {tabs.map((x) => <button key={x.id} type="button" aria-current={tab === x.id ? "page" : undefined} onClick={() => setTab(x.id)}>{x.label}</button>)}
      </nav>
    </div>
  );
}

function MiniEvents() {
  const { t } = useI18n();
  const [open, setOpen] = useState<string | null>(null);
  const q = useQuery({
    queryKey: ["events", "mini"],
    queryFn: async () => {
      const nowIso = new Date().toISOString();
      const [scheduled, active] = await Promise.all([
        get<Page<EventT>>("events", { status: "SCHEDULED", from: nowIso, limit: 30 }),
        get<Page<EventT>>("events", { status: "ACTIVE", limit: 30 }),
      ]);
      const seen = new Set<string>();
      const items: EventT[] = [];
      for (const e of [...active.items, ...scheduled.items]) {
        if (!seen.has(e.id)) {
          seen.add(e.id);
          items.push(e);
        }
      }
      items.sort((a, b) => a.starts_at.localeCompare(b.starts_at));
      return { items, total: items.length, limit: 30, offset: 0 };
    },
  });
  const onBack = useCallback(() => setOpen(null), []);
  if (open) return <MiniEvent id={open} onBack={onBack} />;
  return (
    <Card title={t("mini.upcomingEvents")}>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <ul className="list">
            {d.items.map((e) => (
              <li key={e.id} className="row between">
                <span>
                  <button type="button" className="linklike" onClick={() => setOpen(e.id)}><strong>{e.title}</strong></button><br />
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

function MiniEvent({ id, onBack }: { id: string; onBack: () => void }) {
  const { t } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  useEffect(() => {
    const bb = telegramWebApp()?.BackButton;
    bb?.show();
    bb?.onClick(onBack);
    return () => { bb?.offClick(onBack); bb?.hide(); };
  }, [onBack]);
  const ev = useQuery({ queryKey: ["event", id], queryFn: () => get<EventT>(`events/${id}`) });
  const parts = useQuery({ queryKey: ["event", id, "participants", "me"], queryFn: () => get<ParticipantsPage>(`events/${id}/participants`, { limit: 200 }) });
  const me = parts.data?.items.find((p) => p.user_id === s.me.user.id);
  const rsvp = useMutation({
    mutationFn: (status: string) => post(`events/${id}/rsvp`, { status }),
    onSuccess: () => { toast(t("mini.responseSaved")); void qc.invalidateQueries({ queryKey: ["event", id] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  if (ev.isPending) return <Loading />;
  if (ev.error) return <ErrorState error={ev.error} onRetry={() => ev.refetch()} />;
  const e = ev.data!;
  return (
    <Card title={e.title}>
      <Button variant="ghost" onClick={onBack}>← {t("common.back")}</Button>
      <p><TimeRange start={e.starts_at} end={e.ends_at} /></p>
      <p>{e.location_text ?? e.location_mode.toLowerCase()}</p>
      {e.description ? <p className="pre small">{e.description}</p> : null}
      {e.capabilities.includes("rsvp") ? (
        <>
          <p>{t("mini.yourResponse")}: {me ? <Badge value={me.rsvp_status} /> : t("mini.noneYet")}</p>
          <div className="row">
            {(["ACCEPTED", "TENTATIVE", "DECLINED"] as const).map((x) => (
              <Button key={x} variant={me?.rsvp_status === x ? "primary" : "secondary"} aria-pressed={me?.rsvp_status === x}
                busy={rsvp.isPending && rsvp.variables === x} onClick={() => rsvp.mutate(x)}>
                {x === "ACCEPTED" ? t("mini.going") : x === "TENTATIVE" ? t("mini.maybe") : t("mini.notGoing")}
              </Button>
            ))}
          </div>
        </>
      ) : null}
    </Card>
  );
}

function MiniFood() {
  const { t } = useI18n();
  const [open, setOpen] = useState<FoodSession | null>(null);
  const q = useQuery({ queryKey: ["food", "sessions", "OPEN"], queryFn: () => get<FoodSession[]>("food/sessions", { status: "OPEN" }) });
  const onBack = useCallback(() => setOpen(null), []);
  useEffect(() => {
    if (!open) return;
    const bb = telegramWebApp()?.BackButton;
    bb?.show();
    bb?.onClick(onBack);
    return () => { bb?.offClick(onBack); bb?.hide(); };
  }, [open, onBack]);
  if (open) {
    return (
      <div className="stack">
        <Button variant="ghost" onClick={onBack}>← {t("common.back")}</Button>
        <h2>{open.title}</h2>
        <p className="small muted">{t("food.deadline")}: <DateTime iso={open.deadline_at} /></p>
        <MyOrderEditor fs={open} editable={new Date(open.deadline_at) > new Date()} />
      </div>
    );
  }
  return (
    <Card title={t("mini.openFood")}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="list">
            {rows.map((f) => (
              <li key={f.id}><button type="button" className="linklike" onClick={() => setOpen(f)}><strong>{f.title}</strong></button><br />
                <span className="small muted">{t("food.deadline")}: <DateTime iso={f.deadline_at} /></span></li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}

function MiniBookings() {
  const { t } = useI18n();
  const resources = useQuery({
    queryKey: ["resources", "mini"],
    queryFn: () => get<Resource[]>("resources"),
  });
  const q = useQuery({
    queryKey: ["bookings", "mine", "mini"],
    queryFn: () => get<Page<Booking>>("bookings", { mine: true, from: new Date().toISOString(), limit: 30 }),
  });
  const byId = new Map((resources.data ?? []).map((r) => [r.id, r]));
  return (
    <Card title={t("mini.myBookings")}>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <ul className="list">
            {d.items.map((b) => {
              const r = byId.get(b.resource_id);
              return (
                <li key={b.id}>
                  <div className="row between">
                    <strong>{r ? r.name : t("nav.resources")}{r?.location ? ` (${r.location})` : ""}</strong>
                    <Badge value={b.status} />
                  </div>
                  <div className="small"><TimeRange start={b.starts_at} end={b.ends_at} /></div>
                  {b.purpose ? <div className="small muted">{b.purpose}</div> : null}
                </li>
              );
            })}
          </ul>
        )}
      </Query>
    </Card>
  );
}
