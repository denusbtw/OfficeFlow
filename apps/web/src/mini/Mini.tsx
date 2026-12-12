import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ApiError, errorMessage, get, post } from "../api/client";
import type { Booking, EventT, FoodSession, Page, ParticipantsPage } from "../api/types";
import { SessionProvider, useAuthState, useSession } from "../app/session";
import { useI18n } from "../i18n";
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

const LINK_ERRORS: Record<string, string> = {
  telegram_not_linked: "This Telegram account is not linked to OfficeFlow yet. Open OfficeFlow in a browser, go to Account → Telegram and link it, then reopen this app.",
  invalid_init_data: "Telegram did not confirm who you are. Close and reopen the app from the bot.",
  init_data_replayed: "This launch was already used. Close and reopen the app from the bot.",
};

/** Signs in with Telegram's signed initData, then shows the mini app. */
export function MiniApp({ initData }: { initData: string | null }) {
  const qc = useQueryClient();
  const [state, setState] = useState<"auth" | "ready" | { error: string }>(initData ? "auth" : { error: "Open this app from the OfficeFlow bot in Telegram." });
  useEffect(() => {
    if (!initData) return;
    let live = true;
    post("auth/telegram/mini-app", { init_data: initData }, { org: false })
      .then(async () => {
        await qc.invalidateQueries({ queryKey: ["me"] });
        if (live) setState("ready");
      })
      .catch((e) => {
        if (live) setState({ error: e instanceof ApiError && LINK_ERRORS[e.code] ? LINK_ERRORS[e.code] : errorMessage(e) });
      });
    return () => { live = false; };
  }, [initData, qc]);
  if (state === "auth") return <Loading />;
  if (typeof state === "object") return <div className="mini-app"><div className="notice bad" role="alert">{state.error}</div></div>;
  return <MiniSession />;
}

function MiniSession() {
  const auth = useAuthState();
  if (auth.status === "loading") return <Loading />;
  if (auth.status === "anonymous") return <div className="mini-app"><div className="notice bad" role="alert">Your session ended. Close and reopen the app from the bot.</div></div>;
  if (!auth.session.orgId) return <div className="mini-app"><div className="notice">You are not a member of any organization yet.</div></div>;
  return <SessionProvider session={auth.session}><MiniShell /></SessionProvider>;
}

type MiniTab = "events" | "food" | "bookings" | "ai";

export function MiniShell() {
  const s = useSession();
  const tabs = ([
    { id: "events", label: "Events", show: s.moduleOn("events") },
    { id: "food", label: "Food", show: s.moduleOn("food") },
    { id: "bookings", label: "Bookings", show: s.moduleOn("booking") },
    { id: "ai", label: "Assistant", show: true },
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
      <nav className="mini-nav" aria-label="Sections" style={{ gridTemplateColumns: `repeat(${tabs.length}, 1fr)` }}>
        {tabs.map((x) => <button key={x.id} type="button" aria-current={tab === x.id ? "page" : undefined} onClick={() => setTab(x.id)}>{x.label}</button>)}
      </nav>
    </div>
  );
}

function MiniEvents() {
  const [open, setOpen] = useState<string | null>(null);
  const q = useQuery({
    queryKey: ["events", "mini"],
    queryFn: () => get<Page<EventT>>("events", { status: "SCHEDULED", from: new Date().toISOString(), limit: 30 }),
  });
  if (open) return <MiniEvent id={open} onBack={() => setOpen(null)} />;
  return (
    <Card title="Upcoming events">
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <ul className="list">
            {d.items.map((e) => (
              <li key={e.id}><button type="button" className="linklike" onClick={() => setOpen(e.id)}><strong>{e.title}</strong></button><br />
                <span className="small muted"><TimeRange start={e.starts_at} end={e.ends_at} /></span></li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}

function MiniEvent({ id, onBack }: { id: string; onBack: () => void }) {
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
    onSuccess: () => { toast("Response saved"); void qc.invalidateQueries({ queryKey: ["event", id] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  if (ev.isPending) return <Loading />;
  if (ev.error) return <ErrorState error={ev.error} onRetry={() => ev.refetch()} />;
  const e = ev.data!;
  return (
    <Card title={e.title}>
      <Button variant="ghost" onClick={onBack}>← Back</Button>
      <p><TimeRange start={e.starts_at} end={e.ends_at} /></p>
      <p>{e.location_text ?? e.location_mode.toLowerCase()}</p>
      {e.description ? <p className="pre small">{e.description}</p> : null}
      {e.capabilities.includes("rsvp") ? (
        <>
          <p>Your response: {me ? <Badge value={me.rsvp_status} /> : "none yet"}</p>
          <div className="row">
            {(["ACCEPTED", "TENTATIVE", "DECLINED"] as const).map((x) => (
              <Button key={x} variant={me?.rsvp_status === x ? "primary" : "secondary"} aria-pressed={me?.rsvp_status === x}
                busy={rsvp.isPending && rsvp.variables === x} onClick={() => rsvp.mutate(x)}>
                {x === "ACCEPTED" ? "Going" : x === "TENTATIVE" ? "Maybe" : "Not going"}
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
  if (open) {
    return (
      <div className="stack">
        <Button variant="ghost" onClick={() => setOpen(null)}>← Back</Button>
        <h2>{open.title}</h2>
        <p className="small muted">{t("food.deadline")}: <DateTime iso={open.deadline_at} /></p>
        <MyOrderEditor fs={open} editable={new Date(open.deadline_at) > new Date()} />
      </div>
    );
  }
  return (
    <Card title="Open food orders">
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
  const q = useQuery({
    queryKey: ["bookings", "mine", "mini"],
    queryFn: () => get<Page<Booking>>("bookings", { mine: true, from: new Date().toISOString(), limit: 30 }),
  });
  return (
    <Card title="My bookings">
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <ul className="list">
            {d.items.map((b) => (
              <li key={b.id}><TimeRange start={b.starts_at} end={b.ends_at} /> <Badge value={b.status} /><br /><span className="small muted">{b.purpose}</span></li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}
