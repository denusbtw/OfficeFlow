import "./Finance.css";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { errorMessage, get, post } from "../../api/client";
import type { Category, FinanceRequest, Page } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { todayIn } from "../../app/time";
import { enumLabel, formatNumber, useI18n, type MessageKey } from "../../i18n";
import { CsvImport } from "../../ui/CsvImport";
import { DateOnly, DateTime, Money } from "../../ui/format";
import {
  Badge, Button, Card, DataTable, Dialog, PageHeader, Pagination, Query, SelectInput, Stat, TabPanel, Tabs, TextArea, TextInput, useToast,
} from "../../ui/ui";
import { parseAmount, useIdempotencyKey } from "./amount";
import { useApprover } from "./approver";
import { Budgets } from "./Budgets";
import { FinanceOps } from "./FinanceOps";
import { Reports } from "./Reports";
import { FinanceSettings } from "./Settings";
import { TaxTools } from "./Tax";

export { parseAmount } from "./amount";
export { FinanceRequestPage } from "./Request";

type Tab = "mine" | "inbox" | "all" | "budgets" | "ops" | "reports" | "tax" | "settings";
const LIMIT = 20;
const STATUSES = ["DRAFT", "PENDING_APPROVAL", "PARTIALLY_APPROVED", "APPROVED", "REJECTED", "COMPLETED", "CANCELLED"];
const LABELS: Record<Tab, MessageKey> = {
  mine: "finance.myRequests", inbox: "finance.inbox", all: "finance.allRequests", budgets: "finance.budgets",
  ops: "finance.opsTab", reports: "finance.variance", tax: "finance.tax", settings: "finance.settings",
};

export function Finance() {
  const { t } = useI18n();
  const s = useSession();
  const [params, setParams] = useSearchParams();
  const [creating, setCreating] = useState(false);
  const [importing, setImporting] = useState(false);
  const qc = useQueryClient();
  const toast = useToast();
  const { currency } = useOrgFormat();
  const importKey = useIdempotencyKey("fin-import");
  const approve = s.can("finance.approve");
  const approver = useApprover();
  const reports = s.can("finance.view_reports");
  const policies = s.can("finance.manage_policies");
  const ids: Tab[] = [
    "mine",
    ...(approver ? (["inbox"] as const) : []),
    ...(reports ? (["all"] as const) : []),
    ...(reports || policies ? (["budgets", "ops"] as const) : []),
    ...(reports ? (["reports"] as const) : []),
    "tax",
    ...(approve || policies ? (["settings"] as const) : []),
  ];
  // The tab lives in the URL so links such as /finance?tab=inbox work.
  const asked = params.get("tab") as Tab | null;
  const tab: Tab = asked && ids.includes(asked) ? asked : approver ? "inbox" : "mine";
  return (
    <div className="finance-workspace">
      <PageHeader title={t("finance.title")}
        actions={s.can("finance.create_request") ? (
          <>
            <Button onClick={() => setImporting(true)}>{t("common.importCsv")}</Button>
            <Button variant="primary" onClick={() => setCreating(true)}>{t("finance.new")}</Button>
          </>
        ) : null} />
      <Tabs idPrefix="finance" label={t("finance.title")} tabs={ids.map((id) => ({ id, label: t(LABELS[id]) }))} value={tab}
        onChange={(id) => setParams({ tab: id }, { replace: true })} />
      <TabPanel idPrefix="finance" id={tab} active>
        {tab === "mine" || tab === "inbox" || tab === "all" ? <RequestList key={tab} mode={tab} /> : null}
        {tab === "budgets" ? <Budgets /> : null}
        {tab === "ops" ? <FinanceOps /> : null}
        {tab === "reports" ? <Reports /> : null}
        {tab === "tax" ? <TaxTools /> : null}
        {tab === "settings" ? <FinanceSettings /> : null}
      </TabPanel>
      {importing ? (
        <CsvImport title={t("finance.importRequests")} path="finance/requests/import" columns={["title", "category", "amount", "expected_on"]}
          optional={["currency", "kind", "description"]} note={t("finance.importNote", { currency })} idempotencyKey={importKey}
          onClose={() => setImporting(false)} onDone={(r) => {
            toast(t("csv.done", { created: r.created, updated: r.updated ?? 0 }));
            void qc.invalidateQueries({ queryKey: ["finance"] });
          }} />
      ) : null}
      {creating ? <NewRequest onClose={() => setCreating(false)} /> : null}
    </div>
  );
}

function RequestList({ mode }: { mode: "mine" | "inbox" | "all" }) {
  const { t, locale } = useI18n();
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState("");
  const q = useQuery({
    queryKey: ["finance", "requests", mode, status, offset],
    queryFn: () => get<Page<FinanceRequest>>("finance/requests", {
      mine: mode === "mine" || undefined, awaiting_my_approval: mode === "inbox" || undefined,
      status: status || undefined, limit: LIMIT, offset,
    }),
  });
  const data = q.data;
  const pageAmount = new Map<string, number>();
  for (const request of data?.items ?? []) {
    pageAmount.set(request.currency, (pageAmount.get(request.currency) ?? 0) + request.estimated_amount_minor);
  }
  return (
    <div className="finance-overview stack">
      {data ? (
        <section className="finance-metrics" aria-label={t("finance.overview")}>
          <Stat label={t(mode === "inbox" ? "finance.inbox" : "finance.matchedRequests")} value={formatNumber(data.total, locale)} />
          <Stat label={t("finance.pageRequests")} value={formatNumber(data.items.length, locale)} />
          <Stat label={t("finance.pageEstimate")} value={pageAmount.size ? [...pageAmount].map(([currency, minor]) => <Money key={currency} minor={minor} currency={currency} />) : "—"} />
        </section>
      ) : null}
      <Card title={t("finance.requests")}>
      {mode !== "inbox" ? (
        <div className="finance-list-tools"><SelectInput label={t("common.status")} value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
          <option value="">{t("common.all")}</option>
          {STATUSES.map((x) => <option key={x} value={x}>{enumLabel(x, locale)}</option>)}
        </SelectInput></div>
      ) : null}
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <DataTable caption={t("finance.requests")} rows={d.items} rowKey={(r) => r.id} columns={[
              { header: t("finance.colTitle"), cell: (r) => <div className="finance-record-title"><Link to={`/finance/${r.id}`}>{r.title}</Link><span className="muted small">{enumLabel(r.kind, locale)}</span></div> },
              { header: t("finance.amount"), numeric: true, cell: (r) => <Money minor={r.estimated_amount_minor} currency={r.currency} /> },
              { header: t("finance.expectedOn"), cell: (r) => <DateOnly iso={r.expected_on} /> },
              { header: t("common.status"), cell: (r) => <Badge value={r.status} /> },
              { header: t("finance.submittedAt"), cell: (r) => <DateTime iso={r.submitted_at} /> },
            ]} />
            <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
      </Card>
    </div>
  );
}

function NewRequest({ onClose }: { onClose: () => void }) {
  const { t, locale } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const nav = useNavigate();
  const { tz, currency } = useOrgFormat();
  const cats = useQuery({ queryKey: ["finance", "categories"], queryFn: () => get<Category[]>("finance/categories") });
  const [f, setF] = useState({ title: "", description: "", kind: "PURCHASE", category: "", amount: "", expected: todayIn(tz), submit: true });
  const keyFor = useIdempotencyKey("fin");
  const amount = parseAmount(f.amount, currency);
  const create = useMutation({
    mutationFn: async () => {
      const body = {
        title: f.title.trim(), description: f.description, kind: f.kind, category_id: f.category,
        estimated_amount_minor: amount, expected_on: f.expected, currency,
      };
      const r = await post<FinanceRequest>("finance/requests", body, { headers: { "Idempotency-Key": keyFor(body) } });
      if (!f.submit) return { r, submitError: null };
      // The draft exists even when submitting fails; say so and open it.
      try {
        return { r: await post<FinanceRequest>(`finance/requests/${r.id}/submit`), submitError: null };
      } catch (e) {
        return { r, submitError: e };
      }
    },
    onSuccess: ({ r, submitError }) => {
      if (submitError) toast(t("finance.submitFailed", { error: errorMessage(submitError) }), "bad");
      else toast(t(f.submit ? "finance.submitted" : "finance.draftSaved"));
      void qc.invalidateQueries({ queryKey: ["finance"] });
      onClose();
      void nav(`/finance/${r.id}`);
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const ok = f.title.trim() && f.category && amount !== null && f.expected;
  return (
    <Dialog open title={t("finance.new")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!ok} busy={create.isPending} onClick={() => create.mutate()}>{t(f.submit ? "finance.createSubmit" : "finance.saveDraft")}</Button>
      </>
    }>
      <TextInput label={t("finance.colTitle")} required value={f.title} maxLength={200} onChange={(e) => setF({ ...f, title: e.target.value })} />
      <TextArea label={t("finance.description")} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
      <SelectInput label={t("finance.kind")} value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>
        <option value="PURCHASE">{enumLabel("PURCHASE", locale)}</option>
        <option value="REIMBURSEMENT">{enumLabel("REIMBURSEMENT", locale)}</option>
      </SelectInput>
      <SelectInput label={t("finance.category")} required value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })}
        hint={cats.data && !cats.data.some((c) => !c.archived) ? t("finance.noCategories") : undefined}
        error={cats.error ? errorMessage(cats.error) : null}>
        <option value="">—</option>
        {(cats.data ?? []).filter((c) => !c.archived).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
      </SelectInput>
      <TextInput label={t("finance.amountIn", { currency })} required inputMode="decimal" value={f.amount}
        onChange={(e) => setF({ ...f, amount: e.target.value })} error={f.amount && amount === null ? t("finance.amountInvalid") : null} />
      <TextInput label={t("finance.expectedOn")} required type="date" value={f.expected} onChange={(e) => setF({ ...f, expected: e.target.value })} />
      <label className="check"><input type="checkbox" checked={f.submit} onChange={(e) => setF({ ...f, submit: e.target.checked })} /> {t("finance.submitNow")}</label>
    </Dialog>
  );
}
