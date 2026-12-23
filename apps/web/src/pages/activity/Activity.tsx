import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useState } from "react";
import { Link } from "react-router";
import { errorMessage, get, post } from "../../api/client";
import type { Notification, Page } from "../../api/types";
import { useOrgFormat } from "../../app/session";
import { formatDate, useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Button, Card, PageHeader, Pagination, Query, useToast } from "../../ui/ui";
import { usePageInRange } from "../../ui/usePageInRange";
import { Approvals } from "./Approvals";
import "./activity.css";

const LIMIT = 25;

/** Where a notification points, from the ids the platform puts in its data. */
export function notificationLink(n: Pick<Notification, "data">): string | null {
  const d = n.data as Record<string, unknown>;
  if (typeof d.event_id === "string") return `/events/${d.event_id}`;
  if (typeof d.request_id === "string") return `/finance/${d.request_id}`;
  if (typeof d.session_id === "string") return `/food/${d.session_id}`;
  return null;
}

function CategoryIcon({ category }: { category: string }) {
  return <svg viewBox="0 0 24 24" fill="none" width="20" height="20" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    {category === "events" ? <><rect x="4" y="5" width="16" height="15" rx="2"/><path d="M8 3v4m8-4v4M4 10h16M8 14h4"/></> :
      category === "finance" ? <><rect x="5" y="4" width="14" height="16" rx="2"/><path d="M8 8h8m-8 4h8m-8 4h4"/></> :
      category === "food" ? <><path d="M4 3v8a3 3 0 0 0 6 0V3M7 3v18m12-18c-3 2-3 5-3 8h3v10M19 3v8"/></> :
      <><path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/></>}
  </svg>;
}

export function Activity() {
  const { t, locale } = useI18n();
  const { tz } = useOrgFormat();
  const qc = useQueryClient();
  const toast = useToast();
  const [unread, setUnread] = useState(false);
  const [offset, setOffset] = useState(0);
  const q = useQuery({
    queryKey: ["notifications", unread, offset],
    queryFn: () => get<Page<Notification>>("notifications", { unread_only: unread || undefined, limit: LIMIT, offset }),
  });
  usePageInRange(q.data?.total, LIMIT, offset, setOffset);
  const read = useMutation({
    mutationFn: (id: string) => post<Notification>(`notifications/${id}/read`),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["notifications"] }),
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const readAll = useMutation({
    mutationFn: () => post("notifications/read-all"),
    onSuccess: () => { toast(t("activity.allMarked")); void qc.invalidateQueries({ queryKey: ["notifications"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <div className="activity-workspace">
      <PageHeader title={t("activity.title")} actions={<Button busy={readAll.isPending} onClick={() => readAll.mutate()}>{t("activity.markAll")}</Button>} />
      <div className="activity-layout">
        <Card className="activity-feed" title={t("activity.notifications")} actions={<label className="check"><input type="checkbox" checked={unread} onChange={(e) => { setUnread(e.target.checked); setOffset(0); }} /> {t("activity.unreadOnly")}</label>}>
          <Query q={q} empty={(d) => d.items.length === 0}>
            {(d) => {
              const items = [...d.items].sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at));
              return <>
                <ul className="activity-timeline list">
                  {items.map((n, index) => {
                    const link = notificationLink(n);
                    const category = link?.split("/")[1] ?? "";
                    const date = formatDate(n.created_at, tz, locale);
                    const firstInDay = index === 0 || formatDate(items[index - 1].created_at, tz, locale) !== date;
                    return <Fragment key={n.id}>
                      {firstInDay ? <li className="activity-day">{date}</li> : null}
                      <li className={`activity-notification ${n.read_at ? "" : "activity-is-unread"}`}>
                        <span className="activity-category-icon" aria-hidden="true"><CategoryIcon category={category} /></span>
                        <div className="activity-notification-body">
                          <div className="activity-notification-meta small muted">
                            <span>{category === "events" ? t("nav.events") : category === "finance" ? t("nav.finance") : category === "food" ? t("nav.food") : t("nav.activity")}</span>
                            <DateTime iso={n.created_at} />
                          </div>
                          <strong>{link ? <Link to={link}>{n.title}</Link> : n.title}</strong>
                          {n.body ? <div className="activity-notification-summary small">{n.body}</div> : null}
                          {!n.read_at ? <Button variant="ghost" className="activity-mark" busy={read.isPending && read.variables === n.id} onClick={() => read.mutate(n.id)}>{t("activity.markRead")}</Button> : null}
                        </div>
                        {!n.read_at ? <span className="activity-unread-dot" aria-hidden="true" /> : null}
                      </li>
                    </Fragment>;
                  })}
                </ul>
                <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
              </>;
            }}
          </Query>
        </Card>
        <Approvals />
      </div>
    </div>
  );
}
