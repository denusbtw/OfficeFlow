import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post, put } from "../../api/client";
import type { AttendanceReport, CheckInCodeOut, EventT, ParticipantsPage } from "../../api/types";
import { enumLabel, useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Badge, Button, Card, DataTable, Query, Stat, useToast } from "../../ui/ui";

const CHOICES = ["PRESENT", "LATE", "ABSENT", "EXCUSED"] as const;
const SUM = {
  PRESENT: "events.sumPresent", LATE: "events.sumLate", ABSENT: "events.sumAbsent", EXCUSED: "events.sumExcused",
} as const;

export function Attendance({ ev }: { ev: EventT }) {
  const { t, locale } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const recordable = ev.status === "ACTIVE" || ev.status === "COMPLETED";
  const [marks, setMarks] = useState<Record<string, string>>({});
  const [qr, setQr] = useState<CheckInCodeOut | null>(null);
  const issueQr = useMutation({
    mutationFn: () => post<CheckInCodeOut>(`events/${ev.id}/check-in-code`, { ttl_minutes: 120 }),
    onSuccess: (code) => {
      setQr(code);
      toast(t("events.qrIssued"));
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const report = useQuery({
    queryKey: ["event", ev.id, "attendance"],
    queryFn: () => get<AttendanceReport>(`events/${ev.id}/attendance`),
  });
  const people = useQuery({
    queryKey: ["event", ev.id, "participants", "attendance"],
    queryFn: () => get<ParticipantsPage>(`events/${ev.id}/participants`, { limit: 200 }),
    enabled: recordable,
  });
  const save = useMutation({
    mutationFn: () => put<AttendanceReport>(`events/${ev.id}/attendance`, {
      entries: Object.entries(marks).map(([user_id, status]) => ({ user_id, status })),
    }),
    onSuccess: (r) => {
      qc.setQueryData(["event", ev.id, "attendance"], r);
      void qc.invalidateQueries({ queryKey: ["event", ev.id, "report"] });
      setMarks({});
      toast(t("events.attendanceSaved"));
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card title={t("events.attendance")} actions={["SCHEDULED", "ACTIVE"].includes(ev.status) ? (
      <Button busy={issueQr.isPending} onClick={() => issueQr.mutate()}>{t("events.qrIssue")}</Button>
    ) : undefined}>
      {qr ? (
        <div className="qr-box">
          <div className="stack">
            <strong>{t("events.qrTitle")}</strong>
            <div className="small"><strong>{t("events.qrToken")}:</strong> <code>{qr.token}</code></div>
            <div className="small muted">{t("events.qrExpires")}: <DateTime iso={qr.expires_at} /></div>
            <div className="small"><code>{qr.check_in_url}</code></div>
          </div>
        </div>
      ) : null}
      <Query q={report}>
        {(r) => (
          <>
            <div className="row">
              {CHOICES.map((c) => <Stat key={c} label={t(SUM[c])} value={r.summary[c] ?? 0} />)}
            </div>
            {r.summary.no_show !== undefined ? <p>{t("events.summaryNoShow", { count: r.summary.no_show })}</p> : null}
            <DataTable caption={t("events.attendance")} rows={r.items} rowKey={(a) => a.user_id} columns={[
              { header: t("events.colName"), cell: (a) => a.full_name },
              { header: t("common.status"), cell: (a) => <Badge value={a.status} /> },
              { header: t("events.colMethod"), cell: (a) => enumLabel(a.method, locale) },
              { header: t("events.colRecorded"), cell: (a) => <DateTime iso={a.recorded_at} /> },
            ]} />
            {recordable ? (
              <>
                <h3>{t("events.attendanceRecord")}</h3>
                <Query q={people}>
                  {(p) => (
                    <DataTable caption={t("events.attendanceRecord")} rows={p.items.filter((x) => x.rsvp_status !== "CANCELLED")}
                      rowKey={(x) => x.user_id} columns={[
                        { header: t("events.colName"), cell: (x) => x.full_name },
                        { header: t("events.colResponse"), cell: (x) => <Badge value={x.rsvp_status} /> },
                        {
                          header: t("common.status"),
                          cell: (x) => (
                            <select aria-label={t("events.attendanceFor", { name: x.full_name })}
                              value={marks[x.user_id] ?? r.items.find((a) => a.user_id === x.user_id)?.status ?? ""}
                              onChange={(e) => setMarks((m) => ({ ...m, [x.user_id]: e.target.value }))}>
                              <option value="" disabled>{t("events.attendanceUnset")}</option>
                              {CHOICES.map((c) => <option key={c} value={c}>{enumLabel(c, locale)}</option>)}
                            </select>
                          ),
                        },
                      ]} />
                  )}
                </Query>
                <Button variant="primary" disabled={!Object.keys(marks).length} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button>
              </>
            ) : <p className="muted">{t("events.attendanceHint")}</p>}
          </>
        )}
      </Query>
    </Card>
  );
}
