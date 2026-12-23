import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { downloadFile, errorMessage, get } from "../../api/client";
import type { VarianceRow } from "../../api/types";
import { formatNumber, useI18n } from "../../i18n";
import { Money } from "../../ui/format";
import { Badge, Button, Card, DataTable, Query, Stat, TextInput, useToast } from "../../ui/ui";

interface ApprovalStats { pending: number; approved: number; rejected: number; cancelled: number; avg_hours_to_decision: number | null }

export function Reports() {
  const { t, locale } = useI18n();
  const toast = useToast();
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [exporting, setExporting] = useState(false);
  const range = { from: from || undefined, to: to || undefined };
  const stats = useQuery({ queryKey: ["finance", "approvals", from, to], queryFn: () => get<ApprovalStats>("finance/reports/approvals", range) });
  const variance = useQuery({ queryKey: ["finance", "variance", from, to], queryFn: () => get<VarianceRow[]>("finance/reports/variance", range) });
  const exportCsv = async () => {
    setExporting(true);
    try {
      await downloadFile("finance/reports/export.csv", "finance-export.csv", range);
    } catch (e) {
      toast(errorMessage(e), "bad");
    } finally {
      setExporting(false);
    }
  };
  return (
    <>
      <Card title={t("finance.approvalStats")}>
        <Query q={stats}>
          {(d) => (
            <div className="finance-report-summary">
            {d.pending + d.approved + d.rejected + d.cancelled > 0 ? (
              <div className="finance-status-distribution" aria-hidden="true">
                <span data-tone="pending" style={{ flexGrow: d.pending }} />
                <span data-tone="approved" style={{ flexGrow: d.approved }} />
                <span data-tone="rejected" style={{ flexGrow: d.rejected }} />
                <span data-tone="cancelled" style={{ flexGrow: d.cancelled }} />
              </div>
            ) : null}
            <div className="stats finance-report-stats">
              <Stat label={t("finance.pending")} value={formatNumber(d.pending, locale)} />
              <Stat label={t("finance.approved")} value={formatNumber(d.approved, locale)} />
              <Stat label={t("finance.rejected")} value={formatNumber(d.rejected, locale)} />
              <Stat label={t("finance.cancelled")} value={formatNumber(d.cancelled, locale)} />
              <Stat label={t("finance.avgHours")} value={formatNumber(d.avg_hours_to_decision, locale, { maximumFractionDigits: 1 })} />
            </div>
            </div>
          )}
        </Query>
      </Card>
      <Card title={t("finance.variance")} actions={<Button busy={exporting} onClick={() => void exportCsv()}>{t("common.exportCsv")}</Button>}>
        <div className="row">
          <TextInput label={t("finance.from")} type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
          <TextInput label={t("finance.to")} type="date" value={to} onChange={(e) => setTo(e.target.value)} />
        </div>
        <Query q={variance} empty={(d) => d.length === 0}>
          {(rows) => (
            <DataTable caption={t("finance.variance")} rows={rows} rowKey={(x) => x.request_id} columns={[
              { header: t("finance.colTitle"), cell: (x) => <Link to={`/finance/${x.request_id}`}>{x.title}</Link> },
              { header: t("common.status"), cell: (x) => <Badge value={x.status} /> },
              { header: t("finance.estimated"), numeric: true, cell: (x) => <Money minor={x.estimated_minor} currency={x.currency} /> },
              { header: t("finance.approved"), numeric: true, cell: (x) => <Money minor={x.approved_minor} currency={x.currency} /> },
              { header: t("finance.actual"), numeric: true, cell: (x) => <Money minor={x.actual_minor} currency={x.currency} /> },
              { header: t("finance.difference"), numeric: true, cell: (x) => <><Money minor={x.variance_minor} currency={x.currency} /> ({formatNumber(x.variance_percent, locale)}%)</> },
            ]} />
          )}
        </Query>
      </Card>

    </>
  );
}
