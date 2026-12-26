import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post } from "../../api/client";
import type { Job, OutboxDelivery, Page } from "../../api/types";
import { enumLabel, useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Badge, Button, Card, ConfirmButton, Pagination, Query, useToast } from "../../ui/ui";
import { usePageInRange } from "../../ui/usePageInRange";

export function Outbox() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [status, setStatus] = useState("DEAD");
  const [offset, setOffset] = useState(0);
  const q = useQuery({
    queryKey: ["outbox", status, offset],
    queryFn: () => get<Page<OutboxDelivery>>("outbox/deliveries", { status: status || undefined, limit: 25, offset }),
  });
  usePageInRange(q.data?.total, 25, offset, setOffset);
  const replay = useMutation({
    mutationFn: (id: string) => post(`outbox/deliveries/${id}/replay`),
    onSuccess: () => { toast(t("integrations.replayQueued")); void qc.invalidateQueries({ queryKey: ["outbox"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const replayAll = useMutation({
    mutationFn: () => post("outbox/deliveries/replay-dead"),
    onSuccess: () => { toast(t("integrations.replayQueued")); void qc.invalidateQueries({ queryKey: ["outbox"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const discard = useMutation({
    mutationFn: (id: string) => post(`outbox/deliveries/${id}/discard`),
    onSuccess: () => { toast(t("integrations.discarded")); void qc.invalidateQueries({ queryKey: ["outbox"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card>
      <p className="muted small">{t("integrations.consumerScope")}</p>
      <ConfirmButton variant="secondary" message={t("integrations.replayAllConfirm")} onConfirm={() => replayAll.mutate()}>{t("integrations.replayAll")}</ConfirmButton>
      <label>{t("common.status")}{" "}
        <select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
          {["DEAD", "PENDING", "DELIVERED", "DISCARDED", ""].map((x) => <option key={x} value={x}>{x ? enumLabel(x) : t("integrations.allStatuses")}</option>)}
        </select>
      </label>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <div className="table-wrap" role="region" aria-label={t("integrations.outbox")} tabIndex={0}>
              <table className="small">
                <thead><tr><th>{t("integrations.created")}</th><th>{t("integrations.event")}</th><th>{t("integrations.consumer")}</th><th>{t("common.status")}</th><th>{t("integrations.deliveredAt")}</th><th>{t("integrations.attempts")}</th><th>{t("integrations.error")}</th><th>{t("common.actions")}</th></tr></thead>
                <tbody>
                  {d.items.map((x) => (
                    <tr key={x.id}>
                      <td><DateTime iso={x.created_at} /></td><td><code>{x.event_type}</code></td><td>{x.consumer}</td>
                      <td><Badge value={x.status} /></td><td>{x.delivered_at ? <DateTime iso={x.delivered_at} /> : "—"}</td><td className="num">{x.attempts}</td>
                      <td className="error-text">{x.last_error ?? ""}</td>
                      <td>{x.status === "DEAD" ? (
                        <span className="row">
                          <Button onClick={() => replay.mutate(x.id)}>{t("integrations.replay")}</Button>
                          <ConfirmButton message={t("integrations.discardConfirm")} onConfirm={() => discard.mutate(x.id)}>{t("integrations.discard")}</ConfirmButton>
                        </span>
                      ) : null}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination total={d.total} limit={25} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
    </Card>
  );
}

export function Jobs() {
  const { t } = useI18n();
  const q = useQuery({ queryKey: ["jobs"], queryFn: () => get<Job[]>("platform/jobs"), refetchInterval: 30_000 });
  return (
    <Card>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <div className="table-wrap" role="region" aria-label={t("integrations.jobs")} tabIndex={0}>
            <table className="small">
              <thead><tr><th>{t("integrations.job")}</th><th>{t("integrations.every")}</th><th>{t("integrations.lastRun")}</th><th>{t("common.status")}</th><th>{t("integrations.runs")}</th><th>{t("integrations.nextRun")}</th></tr></thead>
              <tbody>
                {rows.map((j) => (
                  <tr key={j.name}>
                    <td><code>{j.name}</code>{j.last_error ? <div className="error-text">{j.last_error}</div> : null}</td>
                    <td>{t("integrations.seconds", { seconds: j.interval_seconds })}</td><td><DateTime iso={j.last_finished_at} /></td>
                    <td>{j.last_status ? <Badge value={j.last_status.toUpperCase()} /> : "—"}</td>
                    <td className="num">{j.run_count} / {j.failure_count}</td><td><DateTime iso={j.next_run_at} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Query>
    </Card>
  );
}
