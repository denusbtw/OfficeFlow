import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { del, downloadFile, errorMessage, get, post } from "../../api/client";
import type { Booking, Page, Resource, WaitEntry } from "../../api/types";
import { useOrgFormat } from "../../app/session";
import { formatDateTime, useI18n, type MessageKey } from "../../i18n";
import { TimeRange } from "../../ui/format";
import { Badge, Button, Card, ConfirmButton, DataTable, Pagination, Query, useToast } from "../../ui/ui";
import { Reschedule } from "./dialogs";

const LIMIT = 20;

export function MyBookings() {
  const { t, locale } = useI18n();
  const { tz } = useOrgFormat();
  const qc = useQueryClient();
  const toast = useToast();
  const [offset, setOffset] = useState(0);
  const [moving, setMoving] = useState<Booking | null>(null);
  const resources = useQuery({ queryKey: ["resources", "names"], queryFn: () => get<Resource[]>("resources", { include_inactive: true }) });
  const q = useQuery({
    queryKey: ["bookings", "mine", offset],
    queryFn: () => get<Page<Booking>>("bookings", { mine: true, limit: LIMIT, offset }),
  });
  const action = useMutation({
    mutationFn: ({ b, verb }: { b: Booking; verb: "cancel" | "check-in" | "retry-sync"; done: MessageKey }) =>
      post<Booking>(`bookings/${b.id}/${verb}`, verb === "cancel" ? {} : undefined),
    onSuccess: (_, v) => {
      toast(t(v.done));
      void qc.invalidateQueries({ queryKey: ["bookings"] });
      void qc.invalidateQueries({ queryKey: ["availability"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const busy = (b: Booking, verb: string) => action.isPending && action.variables?.b.id === b.id && action.variables.verb === verb;
  async function saveIcs(id: string) {
    try {
      await downloadFile(`bookings/${id}/ics`, `booking-${id.slice(0, 8)}.ics`);
    } catch (e) {
      toast(errorMessage(e), "bad");
    }
  }
  const name = (id: string) => resources.data?.find((r) => r.id === id)?.name ?? t("resources.unnamed");
  return (
    <>
    <MyWaitlist name={name} />
    <Card>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <DataTable caption={t("resources.myBookings")} rows={d.items} rowKey={(b) => b.id} columns={[
              {
                header: t("resources.colResource"),
                cell: (b) => <>{name(b.resource_id)}{b.recurrence_group_id ? <span className="muted small"> · {t("resources.recurring")}</span> : null}</>,
              },
              { header: t("resources.colWhen"), cell: (b) => <TimeRange start={b.starts_at} end={b.ends_at} /> },
              {
                header: t("resources.colPurpose"),
                cell: (b) => (
                  <>
                    {b.purpose || "—"}
                    {b.checked_in_at ? <div className="small muted">{t("resources.checkedInAt", { time: formatDateTime(b.checked_in_at, tz, locale) })}</div> : null}
                    {b.sync_error ? <div className="error-text small">{b.sync_error}</div> : null}
                  </>
                ),
              },
              { header: t("resources.colStatus"), cell: (b) => <Badge value={b.status} /> },
              {
                header: t("common.actions"),
                cell: (b) => {
                  const now = Date.now();
                  const open = b.status === "CONFIRMED" && new Date(b.ends_at).getTime() > now;
                  // Server window: from 15 minutes before the start until the end.
                  const canCheckIn = open && !b.checked_in_at && new Date(b.starts_at).getTime() - 15 * 60000 <= now;
                  return (
                    <div className="row">
                      {canCheckIn ? <Button variant="primary" busy={busy(b, "check-in")} onClick={() => action.mutate({ b, verb: "check-in", done: "resources.checkedInToast" })}>{t("resources.checkIn")}</Button> : null}
                      {b.sync_error ? <Button busy={busy(b, "retry-sync")} onClick={() => action.mutate({ b, verb: "retry-sync", done: "resources.syncRetried" })}>{t("resources.retrySync")}</Button> : null}
                      <Button variant="ghost" onClick={() => void saveIcs(b.id)}>{t("common.downloadIcs")}</Button>
                      {open && !b.event_id ? <Button onClick={() => setMoving(b)}>{t("resources.reschedule")}</Button> : null}
                      {["CONFIRMED", "PENDING_EXTERNAL", "SYNC_ERROR", "PENDING_APPROVAL"].includes(b.status) && new Date(b.ends_at).getTime() > now ? (
                        <ConfirmButton message={t("resources.cancelConfirm")} busy={busy(b, "cancel")}
                          onConfirm={() => action.mutate({ b, verb: "cancel", done: "resources.cancelled" })}>{t("resources.cancel")}</ConfirmButton>
                      ) : null}
                    </div>
                  );
                },
              },
            ]} />
            <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
      {moving ? <Reschedule booking={moving} onClose={() => setMoving(null)} /> : null}
    </Card>
    </>
  );
}

/** Shown only to people who wait for something. */
function MyWaitlist({ name }: { name: (resourceId: string) => string }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["waitlist"], queryFn: () => get<WaitEntry[]>("waitlist") });
  const leave = useMutation({
    mutationFn: (id: string) => del(`waitlist/${id}`),
    onSuccess: () => toast(t("resources.waitlistLeft")),
    onError: (e) => toast(errorMessage(e), "bad"),
    onSettled: () => qc.invalidateQueries({ queryKey: ["waitlist"] }),
  });
  if (q.data?.length === 0 || q.isPending) return null;
  return (
    <Card title={t("resources.myWaitlist")}>
      <Query q={q}>
        {(rows) => (
          <DataTable caption={t("resources.myWaitlist")} rows={rows} rowKey={(w) => w.id} columns={[
            { header: t("resources.colResource"), cell: (w) => name(w.resource_id) },
            { header: t("resources.colWhen"), cell: (w) => <TimeRange start={w.starts_at} end={w.ends_at} /> },
            {
              header: t("common.actions"),
              cell: (w) => (
                <ConfirmButton message={t("resources.leaveWaitlistConfirm")} busy={leave.isPending && leave.variables === w.id}
                  onConfirm={() => leave.mutate(w.id)}>{t("resources.leaveWaitlist")}</ConfirmButton>
              ),
            },
          ]} />
        )}
      </Query>
    </Card>
  );
}
