import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { get } from "../api/client";
import type {
  Booking, BudgetUtilization, EventT, FinanceRequest, FoodSession, Job, Notification, OutboxDelivery,
  Page, ParticipantsPage, Resource, Subscription, SummaryRow, SyncIssue,
} from "../api/types";
import { useSession } from "../app/session";
import { formatNumber, useI18n } from "../i18n";
import { moduleName } from "./admin/moduleName";
import { DateTime, Money, TimeRange } from "../ui/format";
import { Badge, Card, Empty, Loading, PageHeader, Query, Stat } from "../ui/ui";

const now = () => new Date().toISOString();
const inDays = (d: number) => new Date(Date.now() + d * 86400000).toISOString();

const CLOSED = ["CANCELLED", "REJECTED", "NO_SHOW"];

/** What is still going to happen: the lists of the API include cancelled items. */
function withoutClosed<T extends { status: string }>(page: Page<T>) {
  const open = page.items.filter((x) => !CLOSED.includes(x.status));
  return { items: open.slice(0, 5), total: page.total - (page.items.length - open.length) };
}

const useUpcomingEvents = (enabled = true) => useQuery({
  queryKey: ["events", "upcoming"],
  queryFn: () => get<Page<EventT>>("events", { from: now(), limit: 50 }),
  select: withoutClosed<EventT>,
  enabled,
});

const useMyUpcomingBookings = (enabled = true) => useQuery({
  queryKey: ["bookings", "mine", "upcoming"],
  queryFn: () => get<Page<Booking>>("bookings", { mine: true, from: now(), limit: 50 }),
  select: withoutClosed<Booking>,
  enabled,
});

function UpcomingEvents() {
  const { t } = useI18n();
  const q = useUpcomingEvents();
  return (
    <Card title={t("dash.upcoming")} actions={<Link to="/events">{t("dash.all")}</Link>}>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <ul className="list">
            {d.items.map((e) => (
              <li key={e.id} className="row between">
                <span><Link to={`/events/${e.id}`}>{e.title}</Link><br /><span className="muted small"><TimeRange start={e.starts_at} end={e.ends_at} /></span></span>
                <Badge value={e.status} />
              </li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}

function Notifications({ title, filter }: { title: string; filter?: (n: Notification) => boolean }) {
  const { t } = useI18n();
  const q = useQuery({
    queryKey: ["notifications", "unread"],
    queryFn: () => get<Page<Notification>>("notifications", { unread_only: true, limit: 20 }),
  });
  return (
    <Card title={title} actions={<Link to="/activity">{t("dash.open")}</Link>}>
      <Query q={q}>
        {(d) => {
          const items = filter ? d.items.filter(filter) : d.items;
          return items.length === 0 ? <Empty /> : (
            <ul className="list">
              {items.slice(0, 5).map((n) => (
                <li key={n.id}><strong>{n.title}</strong><br /><span className="muted small">{n.body}</span></li>
              ))}
            </ul>
          );
        }}
      </Query>
    </Card>
  );
}

function OpenFood() {
  const { t } = useI18n();
  const q = useQuery({ queryKey: ["food", "sessions", "OPEN"], queryFn: () => get<FoodSession[]>("food/sessions", { status: "OPEN" }) });
  return (
    <Card title={t("dash.food")} actions={<Link to="/food">{t("dash.all")}</Link>}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(d) => (
          <ul className="list">
            {d.slice(0, 5).map((s) => (
              <li key={s.id}><Link to={`/food/${s.id}`}>{s.title}</Link><br />
                <span className="muted small">{t("dash.deadline")} <DateTime iso={s.deadline_at} /></span></li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}

function MyBookings() {
  const { t } = useI18n();
  const q = useMyUpcomingBookings();
  const rq = useQuery({ queryKey: ["resources"], queryFn: () => get<Resource[]>("resources") });
  const name = (id: string) => rq.data?.find((r) => r.id === id)?.name ?? "…";
  return (
    <Card title={t("dash.bookings")} actions={<Link to="/resources">{t("dash.book")}</Link>}>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <ul className="list">
            {d.items.map((b) => (
              <li key={b.id} className="row between"><span>{name(b.resource_id)}<br /><span className="muted small"><TimeRange start={b.starts_at} end={b.ends_at} /></span></span><Badge value={b.status} /></li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}

function PendingEvents() {
  const { t } = useI18n();
  const q = useQuery({ queryKey: ["events", "PENDING_APPROVAL"], queryFn: () => get<Page<EventT>>("events", { status: "PENDING_APPROVAL", limit: 10 }) });
  return (
    <Card title={t("dash.pendingEvents")}>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <ul className="list">{d.items.map((e) => <li key={e.id}><Link to={`/events/${e.id}`}>{e.title}</Link> <span className="muted small"><DateTime iso={e.starts_at} /></span></li>)}</ul>
        )}
      </Query>
    </Card>
  );
}

function AttendanceSummaries() {
  const { t } = useI18n();
  const q = useQuery({
    queryKey: ["events", "attendance-summary"],
    queryFn: async () => {
      const evs = await get<Page<EventT>>("events", { status: "SCHEDULED", from: now(), limit: 5 });
      return Promise.all(evs.items.map(async (e) => ({
        e, s: (await get<ParticipantsPage>(`events/${e.id}/participants`, { limit: 1 })).summary as Record<string, number>,
      })));
    },
  });
  return (
    <Card title={t("dash.attendance")}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(d) => (
          <ul className="list" aria-label={t("dash.event")}>
            {d.map(({ e, s }) => (
              <li key={e.id}>
                <Link to={`/events/${e.id}`}>{e.title}</Link>
                <dl className="dashboard-counts">
                  <div><dt>{t("dash.accepted")}</dt><dd>{s.ACCEPTED ?? 0}</dd></div>
                  <div><dt>{t("dash.declined")}</dt><dd>{s.DECLINED ?? 0}</dd></div>
                  <div><dt>{t("dash.noAnswer")}</dt><dd>{(s.INVITED ?? 0) + (s.TENTATIVE ?? 0)}</dd></div>
                </dl>
              </li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}

function ResourceUse() {
  const { t, locale } = useI18n();
  const q = useQuery({
    queryKey: ["bookings", "week"],
    queryFn: async () => {
      const window = { from: now(), to: inDays(7), status: "CONFIRMED", limit: 200 };
      const [res, first] = await Promise.all([get<Resource[]>("resources"), get<Page<Booking>>("bookings", window)]);
      const items = [...first.items];
      while (items.length < first.total && items.length < 2000) {
        const page = await get<Page<Booking>>("bookings", { ...window, offset: items.length });
        if (!page.items.length) break;
        items.push(...page.items);
      }
      return {
        truncated: items.length < first.total,
        rows: res.map((r) => ({
          r,
          hours: items.filter((b) => b.resource_id === r.id)
            .reduce((h, b) => h + (new Date(b.ends_at).getTime() - new Date(b.starts_at).getTime()) / 3600000, 0),
          count: items.filter((b) => b.resource_id === r.id).length,
        })),
      };
    },
  });
  return (
    <Card title={t("dash.resources")} actions={<Link to="/resources">{t("dash.resourcesLink")}</Link>}>
      <Query q={q} empty={(d) => d.rows.length === 0 && !d.truncated}>
        {(d) => (
          <>
            {d.truncated ? <p className="notice" role="status">{t("dash.truncated")}</p> : null}
            <ul className="list" aria-label={t("dash.resource")}>
              {d.rows.map(({ r, hours, count }) => (
                <li key={r.id}>
                  <strong>{r.name}</strong>
                  <dl className="dashboard-counts">
                    <div><dt>{t("dash.bookingCount")}</dt><dd>{count}</dd></div>
                    <div><dt>{t("dash.hours")}</dt><dd>{formatNumber(hours, locale, { maximumFractionDigits: 1 })}</dd></div>
                  </dl>
                </li>
              ))}
            </ul>
          </>
        )}
      </Query>
    </Card>
  );
}

function Approvals() {
  const { t } = useI18n();
  const q = useQuery({ queryKey: ["finance", "inbox"], queryFn: () => get<Page<FinanceRequest>>("finance/requests", { awaiting_my_approval: true, limit: 10 }) });
  return (
    <Card title={t("dash.approvals")} actions={<Link to="/finance?tab=inbox">{t("dash.inbox")}</Link>}>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <ul className="list">{d.items.map((r) => (
            <li key={r.id} className="row between"><Link to={`/finance/${r.id}`}>{r.title}</Link><Money minor={r.estimated_amount_minor} currency={r.currency} /></li>
          ))}</ul>
        )}
      </Query>
    </Card>
  );
}

export function BudgetBars() {
  const { t, locale } = useI18n();
  const q = useQuery({ queryKey: ["finance", "budgets"], queryFn: () => get<BudgetUtilization[]>("finance/reports/budgets") });
  return (
    <Card title={t("dash.budgets")}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(d) => (
          <ul className="list">{d.map((b) => (
            <li key={b.id}>
              <div className="row between"><span>{b.name}</span><span className="small"><Money minor={b.used_minor} currency={b.currency} /> / <Money minor={b.limit_minor} currency={b.currency} /></span></div>
              <div className={`bar ${b.utilization_percent > 100 ? "over" : ""}`} role="meter" aria-valuemin={0} aria-valuemax={100}
                aria-valuenow={Math.max(0, Math.min(100, Math.round(b.utilization_percent)))} aria-valuetext={formatNumber(b.utilization_percent / 100, locale, { style: "percent", maximumFractionDigits: 1 })} aria-label={t("dash.usage", { name: b.name })}>
                <span style={{ width: `${Math.max(0, Math.min(100, b.utilization_percent))}%` }} />
              </div>
            </li>
          ))}</ul>
        )}
      </Query>
    </Card>
  );
}

function SpendSummary() {
  const { t } = useI18n();
  const q = useQuery({ queryKey: ["finance", "summary"], queryFn: () => get<SummaryRow[]>("finance/reports/summary", { group_by: "status" }) });
  return (
    <Card title={t("dash.spend")}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(d) => (
          <div className="table-wrap" role="region" aria-label={t("dash.requests")} tabIndex={0}>
          <table><thead><tr><th>{t("common.status")}</th><th>{t("dash.requests")}</th><th>{t("dash.estimated")}</th><th>{t("dash.approved")}</th><th>{t("dash.actual")}</th></tr></thead>
            <tbody>{d.map((r) => (
              <tr key={`${r.key}-${r.currency}`}><td>{r.key ? <Badge value={r.key} /> : "—"}</td><td className="num">{r.requests}</td>
                <td><Money minor={r.estimated_minor} currency={r.currency} /></td><td><Money minor={r.approved_minor} currency={r.currency} /></td>
                <td><Money minor={r.actual_minor} currency={r.currency} /></td></tr>
            ))}</tbody></table>
          </div>
        )}
      </Query>
    </Card>
  );
}

function AdminHealth() {
  const { t, locale } = useI18n();
  const s = useSession();
  const canHooks = s.can("integrations.manage_webhooks");
  const canOutbox = s.can("outbox.operate");
  const canCal = s.can("integrations.manage_calendars");
  const hooks = useQuery({ queryKey: ["webhooks"], queryFn: () => get<Subscription[]>("webhooks"), enabled: canHooks });
  const dead = useQuery({ queryKey: ["outbox", "DEAD"], queryFn: () => get<Page<OutboxDelivery>>("outbox/deliveries", { status: "DEAD", limit: 1 }), enabled: canOutbox });
  const issues = useQuery({ queryKey: ["calendar", "issues", "OPEN"], queryFn: () => get<Page<SyncIssue>>("calendar-sync-issues", { status: "OPEN", limit: 1 }), enabled: canCal });
  const jobs = useQuery({ queryKey: ["jobs"], queryFn: () => get<Job[]>("platform/jobs"), enabled: s.me.is_platform_operator === true });
  const enabledQueries = [
    ...(canHooks ? [hooks] : []),
    ...(canOutbox ? [dead] : []),
    ...(s.me.is_platform_operator ? [jobs] : []),
    ...(canCal ? [issues] : []),
  ];
  const anyInitialPending = enabledQueries.some((q) => q.isPending);
  const firstError = enabledQueries.find((q) => q.error)?.error;
  return (
    <>
      <Card title={t("dash.modules")} actions={<Link to="/admin">{t("dash.configure")}</Link>}>
        <ul className="list">{s.modules.map((m) => <li key={m.id} className="row between"><span>{moduleName(m.id, locale)}</span><Badge value={m.enabled ? "ACTIVE" : "INACTIVE"} /></li>)}</ul>
      </Card>
      <Card title={t("dash.integrations")} actions={<Link to="/integrations">{t("dash.details")}</Link>}>
        <div className="stats">
          {hooks.data ? <Stat label={t("dash.hooks")} value={hooks.data.filter((h) => h.active).length} /> : null}
          {dead.data ? <Stat label={t("dash.dead")} value={dead.data.total} /> : null}
          {issues.data ? <Stat label={t("dash.issues")} value={issues.data.total} /> : null}
          {s.me.is_platform_operator && jobs.data ? <Stat label={t("dash.failingJobs")} value={jobs.data.filter((j) => j.last_status === "FAILED").length} /> : null}
        </div>
        {anyInitialPending && !firstError ? <Loading /> : null}
        {firstError ? (
          <div className="notice bad" role="alert">
            {t("state.error")}
          </div>
        ) : null}
        {enabledQueries.length === 0 ? <Empty>{t("dash.noIntegrationPerms")}</Empty> : null}
      </Card>
    </>
  );
}

function KpiStrip() {
  const { t } = useI18n();
  const s = useSession();
  const evQ = useUpcomingEvents(s.moduleOn("events"));
  const bkQ = useMyUpcomingBookings(s.moduleOn("booking"));
  const notifQ = useQuery({
    queryKey: ["notifications", "unread"],
    queryFn: () => get<Page<Notification>>("notifications", { unread_only: true, limit: 20 }),
  });
  const finQ = useQuery({
    queryKey: ["finance", "inbox"],
    queryFn: () => get<Page<FinanceRequest>>("finance/requests", { awaiting_my_approval: true, limit: 10 }),
    enabled: s.moduleOn("finance") && s.can("finance.approve"),
  });
  const cards = [
    ...(s.moduleOn("events") && evQ.data ? [{ label: t("dash.kpiEvents"), value: evQ.data.total, to: "/events" }] : []),
    ...(s.moduleOn("booking") && bkQ.data ? [{ label: t("dash.kpiBookings"), value: bkQ.data.total, to: "/resources" }] : []),
    ...(notifQ.data ? [{ label: t("dash.kpiUnread"), value: notifQ.data.total, to: "/activity" }] : []),
    ...(s.moduleOn("finance") && s.can("finance.approve") && finQ.data ? [{ label: t("dash.kpiApprovals"), value: finQ.data.total, to: "/finance?tab=inbox" }] : []),
  ];
  if (!cards.length) return null;
  return (
    <div className="kpi-strip">
      {cards.map((c) => (
        <Link key={c.label} to={c.to} className="kpi-card">
          <span className="kpi-label">{c.label}</span>
          <span className="kpi-value">{c.value}</span>
        </Link>
      ))}
    </div>
  );
}

export function Dashboard() {
  const { t } = useI18n();
  const s = useSession();
  const events = s.moduleOn("events");
  const hr = events && (s.can("events.approve") || s.can("events.view_organization"));
  const office = s.moduleOn("booking") && s.can("bookings.manage_resources");
  const finance = s.moduleOn("finance") && (s.can("finance.approve") || s.can("finance.view_reports"));
  const admin = s.can("organization.manage") || s.can("modules.configure");
  return (
    <>
      <PageHeader title={t("dash.title")}><p className="muted">{s.organization?.name}</p></PageHeader>
      <KpiStrip />
      <div className="grid">
        {events ? <UpcomingEvents /> : null}
        {events ? <Notifications title={t("dash.invitations")} filter={(n) => n.kind.startsWith("events.")} /> : null}
        {s.moduleOn("food") ? <OpenFood /> : null}
        {s.moduleOn("booking") ? <MyBookings /> : null}
        <Notifications title={t("dash.notifications")} />
        {hr ? <PendingEvents /> : null}
        {hr ? <AttendanceSummaries /> : null}
        {office ? <ResourceUse /> : null}
        {finance && s.can("finance.approve") ? <Approvals /> : null}
        {finance && s.can("finance.view_reports") ? <BudgetBars /> : null}
        {finance && s.can("finance.view_reports") ? <SpendSummary /> : null}
        {admin ? <AdminHealth /> : null}
      </div>
    </>
  );
}
