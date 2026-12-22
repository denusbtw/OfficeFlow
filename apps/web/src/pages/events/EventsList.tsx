import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { get } from "../../api/client";
import type { EventT, Page } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { isoToZoned, todayIn, zonedToIso } from "../../app/time";
import { enumLabel, intlLocale, useI18n } from "../../i18n";
import { TimeRange } from "../../ui/format";
import { Badge, Button, Card, DataTable, PageHeader, Pagination, Query, SelectInput } from "../../ui/ui";
import { WEEKDAYS, weekdayName } from "./labels";

const STATUSES = ["", "DRAFT", "PENDING_APPROVAL", "APPROVED", "REJECTED", "SCHEDULED", "ACTIVE", "COMPLETED", "CANCELLED"];
const LIMIT = 20;

export function EventsList() {
  const { t, locale } = useI18n();
  const s = useSession();
  const [status, setStatus] = useState("");
  const [mine, setMine] = useState(false);
  const [archived, setArchived] = useState(false);
  const [offset, setOffset] = useState(0);
  const [view, setView] = useState<"list" | "calendar">("list");
  const q = useQuery({
    queryKey: ["events", "list", status, mine, archived, offset],
    queryFn: () => get<Page<EventT>>("events", { status, mine, archived, limit: LIMIT, offset }),
    enabled: view === "list",
  });
  return (
    <>
      <PageHeader title={t("events.title")}
        actions={
          <>
            {s.can("events.manage_templates") ? <Link className="btn btn-secondary" to="/events/templates">{t("events.templates")}</Link> : null}
            {s.can("events.create") ? (
              <>
                <Link className="btn btn-secondary" to="/events/series">{t("events.series")}</Link>
                <Link className="btn btn-primary" to="/events/new">{t("events.new")}</Link>
              </>
            ) : null}
          </>
        } />
      <Card>
        <div className="row">
          <SelectInput label={t("events.view")} value={view} onChange={(e) => setView(e.target.value as "list")}>
            <option value="list">{t("events.listView")}</option>
            <option value="calendar">{t("events.calendarView")}</option>
          </SelectInput>
          <SelectInput label={t("common.status")} value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            {STATUSES.map((x) => <option key={x} value={x}>{x ? enumLabel(x, locale) : t("common.all")}</option>)}
          </SelectInput>
          <label className="check"><input type="checkbox" checked={mine} onChange={(e) => { setMine(e.target.checked); setOffset(0); }} /> {t("events.mine")}</label>
          <label className="check"><input type="checkbox" checked={archived} onChange={(e) => { setArchived(e.target.checked); setOffset(0); }} /> {t("events.archivedOnly")}</label>
        </div>
        {view === "calendar" ? <MonthView status={status} mine={mine} archived={archived} /> : (
          <Query q={q} empty={(d) => d.items.length === 0}>
            {(d) => (
              <>
                <DataTable caption={t("events.title")} rows={d.items} rowKey={(e) => e.id} columns={[
                  { header: t("events.colTitle"), cell: (e) => <Link to={`/events/${e.id}`}>{e.title}</Link> },
                  { header: t("events.colWhen"), cell: (e) => <TimeRange start={e.starts_at} end={e.ends_at} /> },
                  { header: t("events.colCategory"), cell: (e) => e.category },
                  { header: t("common.status"), cell: (e) => <Badge value={e.status} /> },
                ]} />
                <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
              </>
            )}
          </Query>
        )}
      </Card>
    </>
  );
}

/** First day ("YYYY-MM-01") of the month `delta` months away. */
function shiftMonth(month: string, delta: number): string {
  const [y, m] = month.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1 + delta, 1)).toISOString().slice(0, 10);
}

function MonthView({ status, mine, archived }: { status: string; mine: boolean; archived: boolean }) {
  const { t, locale } = useI18n();
  const { tz } = useOrgFormat();
  const [month, setMonth] = useState(() => `${todayIn(tz).slice(0, 7)}-01`);
  const next = shiftMonth(month, 1);
  const q = useQuery({
    queryKey: ["events", "month", month, status, mine, archived],
    queryFn: () => get<Page<EventT>>("events", {
      status, mine, archived, limit: 200, from: zonedToIso(`${month}T00:00`, tz), to: zonedToIso(`${next}T00:00`, tz),
    }),
  });
  const first = new Date(`${month}T00:00:00Z`);
  const lead = (first.getUTCDay() + 6) % 7;
  const days = new Date(Date.UTC(first.getUTCFullYear(), first.getUTCMonth() + 1, 0)).getUTCDate();
  const title = new Intl.DateTimeFormat(intlLocale(locale), { month: "long", year: "numeric", timeZone: "UTC" }).format(first);
  return (
    <>
      <div className="row between">
        <Button onClick={() => setMonth(shiftMonth(month, -1))}>{t("events.prevMonth")}</Button>
        <h2 aria-live="polite">{title}</h2>
        <Button onClick={() => setMonth(next)}>{t("events.nextMonth")}</Button>
      </div>
      <Query q={q}>
        {(d) => {
          const byDay = new Map<number, EventT[]>();
          for (const e of d.items) {
            const local = isoToZoned(e.starts_at, tz);
            if (local.slice(0, 7) !== month.slice(0, 7)) continue;
            const day = Number(local.slice(8, 10));
            byDay.set(day, [...(byDay.get(day) ?? []), e]);
          }
          return (
            <>
              {d.total > d.items.length ? <p className="notice warn">{t("events.truncated")}</p> : null}
              {byDay.size === 0 ? <p className="muted">{t("events.noEventsMonth")}</p> : null}
              <div className="table-wrap" role="region" aria-label={title} tabIndex={0}>
                <table className="month">
                  <caption className="sr-only">{title}</caption>
                  <thead><tr>{WEEKDAYS.map((w) => <th key={w} scope="col">{weekdayName(w, locale)}</th>)}</tr></thead>
                  <tbody>
                    {Array.from({ length: Math.ceil((lead + days) / 7) }, (_, week) => (
                      <tr key={week}>
                        {WEEKDAYS.map((w) => {
                          const day = week * 7 + w - lead + 1;
                          if (day < 1 || day > days) return <td key={w} />;
                          return (
                            <td key={w}>
                              <div className="muted small">{day}</div>
                              {(byDay.get(day) ?? []).map((e) => (
                                <div key={e.id} className="small">
                                  <Link to={`/events/${e.id}`}>{isoToZoned(e.starts_at, tz).slice(11)} {e.title}</Link>
                                </div>
                              ))}
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          );
        }}
      </Query>
    </>
  );
}
