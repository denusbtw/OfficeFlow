import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { errorMessage, get, post } from "../../api/client";
import type { Notification, Page } from "../../api/types";
import { useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Button, Card, PageHeader, Pagination, Query, useToast } from "../../ui/ui";
import { Approvals } from "./Approvals";

const LIMIT = 25;

/** Where a notification points, from the ids the platform puts in its data. */
export function notificationLink(n: Pick<Notification, "data">): string | null {
  const d = n.data as Record<string, unknown>;
  if (typeof d.event_id === "string") return `/events/${d.event_id}`;
  if (typeof d.request_id === "string") return `/finance/${d.request_id}`;
  if (typeof d.session_id === "string") return `/food/${d.session_id}`;
  return null;
}

export function Activity() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [unread, setUnread] = useState(false);
  const [offset, setOffset] = useState(0);
  const q = useQuery({
    queryKey: ["notifications", unread, offset],
    queryFn: () => get<Page<Notification>>("notifications", { unread_only: unread || undefined, limit: LIMIT, offset }),
  });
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
    <>
      <PageHeader title={t("activity.title")} actions={<Button busy={readAll.isPending} onClick={() => readAll.mutate()}>{t("activity.markAll")}</Button>} />
      <Approvals />
      <Card>
        <label className="check"><input type="checkbox" checked={unread} onChange={(e) => { setUnread(e.target.checked); setOffset(0); }} /> {t("activity.unreadOnly")}</label>
        <Query q={q} empty={(d) => d.items.length === 0}>
          {(d) => (
            <>
              <ul className="list">
                {d.items.map((n) => {
                  const link = notificationLink(n);
                  return (
                    <li key={n.id} className={n.read_at ? "" : "unread"}>
                      <div className="row between">
                        <strong>{link ? <Link to={link}>{n.title}</Link> : n.title}</strong>
                        <span className="muted small"><DateTime iso={n.created_at} /></span>
                      </div>
                      {n.body ? <div className="small">{n.body}</div> : null}
                      {!n.read_at ? <Button variant="ghost" onClick={() => read.mutate(n.id)}>{t("activity.markRead")}</Button> : null}
                    </li>
                  );
                })}
              </ul>
              <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
            </>
          )}
        </Query>
      </Card>
    </>
  );
}
