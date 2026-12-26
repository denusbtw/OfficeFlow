import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { del, errorMessage, get, patch, post } from "../../api/client";
import type { BudgetUtilization, Category, Department } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { formatNumber, useI18n } from "../../i18n";
import { DateOnly, Money } from "../../ui/format";
import { Button, Card, ConfirmButton, DataTable, Dialog, Query, SelectInput, Stat, TextInput, useToast } from "../../ui/ui";
import { parseAmount, toInput } from "./amount";

export function Budgets() {
  const { t, locale } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const manage = s.can("finance.manage_policies");
  const [editing, setEditing] = useState<BudgetUtilization | "new" | null>(null);
  const q = useQuery({ queryKey: ["finance", "budgets"], queryFn: () => get<BudgetUtilization[]>("finance/reports/budgets") });
  const remove = useMutation({
    mutationFn: (id: string) => del(`finance/budgets/${id}`),
    onSuccess: () => { toast(t("finance.budgetDeleted")); void qc.invalidateQueries({ queryKey: ["finance", "budgets"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <div className="stack">
    {q.data ? (
      <section className="finance-metrics" aria-label={t("finance.budgets")}>
        <Stat label={t("finance.budgets")} value={formatNumber(q.data.length, locale)} />
        <Stat label={t("finance.overLimit")} value={formatNumber(q.data.filter((b) => b.utilization_percent > 100).length, locale)} />
      </section>
    ) : null}
    <Card className="finance-budget-card" title={t("finance.budgets")} actions={manage ? <Button variant="primary" onClick={() => setEditing("new")}>{t("finance.newBudget")}</Button> : null}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <DataTable caption={t("finance.budgets")} rows={rows} rowKey={(b) => b.id} columns={[
            { header: t("finance.budget"), cell: (b) => b.name },
            { header: t("finance.period"), cell: (b) => <span className="finance-period"><DateOnly iso={b.period_start} /><span>– <DateOnly iso={b.period_end} /></span></span> },
            { header: t("finance.limit"), numeric: true, cell: (b) => <Money minor={b.limit_minor} currency={b.currency} /> },
            { header: t("finance.pipeline"), cell: (b) => (
              <dl className="finance-budget-breakdown">
                <dt>{t("finance.pendingPipeline")}</dt><dd><Money minor={b.pending_minor ?? 0} currency={b.currency} /></dd>
                <dt>{t("finance.reservedPending")}</dt><dd><Money minor={b.reserved_pending_minor} currency={b.currency} /></dd>
                <dt>{t("finance.outstanding")}</dt><dd><Money minor={b.outstanding_minor} currency={b.currency} /></dd>
              </dl>
            ) },
            { header: t("finance.actual"), numeric: true, cell: (b) => <Money minor={b.actual_minor} currency={b.currency} /> },
            { header: t("finance.remaining"), numeric: true, cell: (b) => <Money minor={b.remaining_minor} currency={b.currency} /> },
            { header: t("finance.used"), cell: (b) => (
              <div className="finance-utilization">
                <div className={`bar ${b.utilization_percent > 100 ? "over" : ""}`} role="meter" aria-valuemin={0} aria-valuemax={100}
                  aria-valuenow={Math.max(0, Math.min(100, Math.round(b.utilization_percent)))} aria-valuetext={formatNumber(b.utilization_percent / 100, locale, { style: "percent", maximumFractionDigits: 1 })} aria-label={t("finance.usedOf", { name: b.name })}>
                  <span style={{ width: `${Math.max(0, Math.min(100, b.utilization_percent))}%` }} />
                </div>
                <span className="small num">{formatNumber(b.utilization_percent / 100, locale, { style: "percent", maximumFractionDigits: 1 })}</span>
              </div>
            ) },
            ...(manage ? [{ header: t("common.actions"), cell: (b: BudgetUtilization) => (
              <span className="row">
                <Button variant="ghost" onClick={() => setEditing(b)}>{t("common.edit")}</Button>
                <ConfirmButton message={t("finance.deleteBudget", { name: b.name })} onConfirm={() => remove.mutate(b.id)}>{t("common.delete")}</ConfirmButton>
              </span>
            ) }] : []),
          ]} />
        )}
      </Query>
      {editing ? <BudgetDialog budget={editing === "new" ? null : editing} onClose={() => setEditing(null)} /> : null}
    </Card>
    </div>
  );
}

function BudgetDialog({ budget, onClose }: { budget: BudgetUtilization | null; onClose: () => void }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const { currency } = useOrgFormat();
  const departments = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments"), enabled: !budget });
  const categories = useQuery({ queryKey: ["finance", "categories"], queryFn: () => get<Category[]>("finance/categories"), enabled: !budget });
  const [f, setF] = useState({
    name: budget?.name ?? "", department: "", category: "", start: budget?.period_start ?? "", end: budget?.period_end ?? "",
    limit: budget ? toInput(budget.limit_minor, budget?.currency ?? currency) : "",
  });
  const limit = parseAmount(f.limit, budget?.currency ?? currency);
  const periodBad = !!f.start && !!f.end && f.end <= f.start;
  const save = useMutation({
    mutationFn: () => budget
      ? patch(`finance/budgets/${budget.id}`, { name: f.name.trim(), limit_minor: limit, period_end: f.end })
      : post("finance/budgets", {
        name: f.name.trim(), department_id: f.department || null, category_id: f.category || null, currency,
        period_start: f.start, period_end: f.end, limit_minor: limit,
      }),
    onSuccess: () => { toast(t("common.saved")); void qc.invalidateQueries({ queryKey: ["finance", "budgets"] }); onClose(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const ok = !!f.name.trim() && limit !== null && !!f.start && !!f.end && !periodBad;
  return (
    <Dialog open title={budget ? t("finance.editBudget") : t("finance.newBudget")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!ok} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button>
      </>
    }>
      <TextInput label={t("finance.name")} required value={f.name} maxLength={200} onChange={(e) => setF({ ...f, name: e.target.value })} />
      {!budget ? (
        <>
          <SelectInput label={t("finance.department")} value={f.department} onChange={(e) => setF({ ...f, department: e.target.value })}>
            <option value="">{t("finance.wholeOrg")}</option>
            {(departments.data ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </SelectInput>
          <SelectInput label={t("finance.category")} value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })}>
            <option value="">{t("finance.allCategories")}</option>
            {(categories.data ?? []).filter((c) => !c.archived).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </SelectInput>
          <TextInput label={t("finance.periodStart")} required type="date" value={f.start} onChange={(e) => setF({ ...f, start: e.target.value })} />
        </>
      ) : null}
      <TextInput label={t("finance.periodEnd")} required type="date" value={f.end} onChange={(e) => setF({ ...f, end: e.target.value })}
        error={periodBad ? t("finance.periodInvalid") : null} />
      <TextInput label={t("finance.limitIn", { currency: budget?.currency ?? currency })} required inputMode="decimal" value={f.limit}
        onChange={(e) => setF({ ...f, limit: e.target.value })} error={f.limit && limit === null ? t("finance.amountInvalid") : null} />
    </Dialog>
  );
}
