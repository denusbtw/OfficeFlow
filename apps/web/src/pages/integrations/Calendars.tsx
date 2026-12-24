import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { errorMessage, get, post } from "../../api/client";
import type { CalendarConnection, Page, SyncIssue } from "../../api/types";
import { useSession } from "../../app/session";
import { enumLabel, useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Badge, Button, Card, Pagination, Query, useToast } from "../../ui/ui";
import { usePageInRange } from "../../ui/usePageInRange";

const checkLabels = {
  NOT_CHECKED: "integrations.probeUnknown", SUCCEEDED: "integrations.probeSuccess",
  FAILED: "integrations.probeFailure", REVOKED: "integrations.probeRevoked",
} as const;

function calendarEvidence(c: CalendarConnection) {
  if (c.revoked_at || c.status === "REVOKED" || c.provider_mode === "DISCONNECTED" || c.check_status === "REVOKED") {
    return { mode: "DISCONNECTED", check: "REVOKED" } as const;
  }
  const mode = c.provider_mode ?? (c.provider === "MOCK" ? "MOCK" : c.provider === "GOOGLE" ? "LIVE" : null);
  const check = c.check_status ?? (c.last_error || c.status === "ERROR" ? "FAILED" : c.last_checked_at && c.status === "ACTIVE" ? "SUCCEEDED" : "NOT_CHECKED");
  return { mode, check };
}

export function Calendars() {
  const { t, locale } = useI18n();
  const session = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const [issueStatus, setIssueStatus] = useState("OPEN");
  const [offset, setOffset] = useState(0);
  const conns = useQuery({ queryKey: ["calendar-connections"], queryFn: () => get<CalendarConnection[]>("calendar-connections") });
  const issues = useQuery({
    queryKey: ["calendar", "issues", issueStatus, "list", offset],
    queryFn: () => get<Page<SyncIssue>>("calendar-sync-issues", { status: issueStatus, limit: 50, offset }),
  });
  usePageInRange(issues.data?.total, 50, offset, setOffset);
  const test = useMutation({
    mutationFn: (id: string) => post<CalendarConnection>(`calendar-connections/${id}/test`),
    onSuccess: (c) => {
      const { check } = calendarEvidence(c);
      toast(t("integrations.connectionStatus", { status: t(checkLabels[check]) }), check === "SUCCEEDED" ? "ok" : "bad");
      void qc.invalidateQueries({ queryKey: ["calendar-connections"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const resolve = useMutation({
    mutationFn: (id: string) => post(`calendar-sync-issues/${id}/resolve`),
    onSuccess: () => { toast(t("integrations.resolved")); void qc.invalidateQueries({ queryKey: ["calendar"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <div className="stack integrations-status">
      {conns.data ? <div className="integration-kpis" aria-label={t("integrations.calendarOverview")}>
        <div className="integration-kpi"><span>{t("integrations.connections")}</span><strong>{conns.data.length}</strong></div>
        <div className="integration-kpi"><span>{t("integrations.checksPassed")}</span><strong>{conns.data.filter(c => calendarEvidence(c).check === "SUCCEEDED").length}</strong></div>
        <div className="integration-kpi"><span>{t("integrations.mockConnections")}</span><strong>{conns.data.filter(c => calendarEvidence(c).mode === "MOCK").length}</strong></div>
        <div className="integration-kpi"><span>{t(issueStatus === "OPEN" ? "integrations.openIssues" : "integrations.resolvedIssues")}</span><strong className={issueStatus === "OPEN" && issues.data?.total ? "kpi-warn" : undefined}>{issues.data?.total ?? "—"}</strong></div>
      </div> : null}
      <Card title={t("integrations.connections")} actions={session.moduleOn("booking") ? <Link to="/resources/calendars">{t("integrations.manageCalendar")}</Link> : undefined}>
        <p className="muted small">{t("integrations.transportHint")}</p>
        <Query q={conns}>
          {(rows) => rows.length === 0 ? <p><Badge value="DISCONNECTED" /> {t("integrations.noCalendars")}</p> : (
            <ul className="list">
              {rows.map((c) => {
                const { mode, check } = calendarEvidence(c);
                return (
                  <li key={c.id} className="integration-connection">
                    <div className="integration-connection-info">
                      <strong>{c.name}</strong> <span className="muted small">{enumLabel(c.provider, locale)}</span>
                      {mode ? <Badge value={mode} /> : <span className="badge badge-neutral">{t("integrations.unknownTransport")}</span>}
                      <div className={check === "FAILED" ? "error-text small" : "small"}>{t(checkLabels[check])}</div>
                      {c.last_checked_at ? <div className="muted small">{t("integrations.lastChecked")}: <DateTime iso={c.last_checked_at} /></div> : null}
                      {c.last_error ? <div className="error-text small">{c.last_error}</div> : null}
                    </div>
                    {mode !== "DISCONNECTED" ? <Button disabled={test.isPending} busy={test.isPending && test.variables === c.id} onClick={() => test.mutate(c.id)}>{t("integrations.test")}</Button> : null}
                  </li>
                );
              })}
            </ul>
          )}
        </Query>
      </Card>
      <Card title={t(issueStatus === "OPEN" ? "integrations.openIssues" : "integrations.resolvedIssues")} actions={
        <label>{t("integrations.issueFilter")} <select value={issueStatus} onChange={(e) => { setIssueStatus(e.target.value); setOffset(0); }}>
          {["OPEN", "RESOLVED"].map((s) => <option key={s} value={s}>{enumLabel(s, locale)}</option>)}
        </select></label>}>
        <Query q={issues} empty={(d) => d.items.length === 0}>
          {(d) => (
            <ul className="list">
              {d.items.map((i) => (
                <li key={i.id} className="row between">
                  <span><Badge value={i.kind.toUpperCase()} /> {i.detail} <span className="muted small"><DateTime iso={i.created_at} /></span></span>
                  {i.status === "OPEN" ? <Button disabled={resolve.isPending} onClick={() => resolve.mutate(i.id)}>{t("integrations.markResolved")}</Button> : i.resolved_at ? <span className="small">{t("integrations.resolved")}: <DateTime iso={i.resolved_at} /></span> : null}
                </li>
              ))}
            </ul>
          )}
        </Query>
        {issues.data ? <Pagination total={issues.data.total} limit={50} offset={offset} onChange={setOffset} /> : null}
      </Card>
    </div>
  );
}
