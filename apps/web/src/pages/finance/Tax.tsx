import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post } from "../../api/client";
import type { TaxCalculateOut, TaxRule } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { todayIn } from "../../app/time";
import { useI18n } from "../../i18n";
import { DateOnly, Money } from "../../ui/format";
import { Button, Card, DataTable, Dialog, Query, SelectInput, TextInput, useToast } from "../../ui/ui";
import { parseAmount, parseNonNegative } from "./amount";

export function TaxTools() {
  const { t } = useI18n();
  const s = useSession();
  const [creating, setCreating] = useState(false);
  const rules = useQuery({ queryKey: ["finance", "tax-rules"], queryFn: () => get<TaxRule[]>("finance/tax-rules") });
  return (
    <>
      {rules.data?.length ? <Calculator rules={rules.data} /> : null}
      <Card title={t("finance.taxRules")} actions={s.can("finance.manage_policies") ? <Button variant="primary" onClick={() => setCreating(true)}>{t("finance.newTaxRule")}</Button> : null}>
        <Query q={rules} empty={(d) => d.length === 0}>
          {(rows) => (
            <DataTable caption={t("finance.taxRules")} rows={rows} rowKey={(x) => x.id} columns={[
              { header: t("finance.name"), cell: (x) => `${x.name} (v${x.version})` },
              { header: t("finance.jurisdiction"), cell: (x) => `${x.country_code} · ${x.regime}` },
              { header: t("finance.ratePercent"), numeric: true, cell: (x) => `${x.rate_percent}%` },
              { header: t("finance.fixedFee"), numeric: true, cell: (x) => <Money minor={x.fixed_fee_minor} currency={x.currency} /> },
              { header: t("finance.effective"), cell: (x) => <><DateOnly iso={x.effective_from} /> – <DateOnly iso={x.effective_to} /></> },
              { header: t("finance.verification"), cell: (x) => (
                <>
                  <span className={`badge badge-${x.is_verified_legal ? "ok" : "warn"}`}>{t(x.is_verified_legal ? "finance.taxVerified" : "finance.taxUnverified")}</span>
                  {x.legal_source ? <div className="small muted">{x.legal_source}</div> : null}
                </>
              ) },
            ]} />
          )}
        </Query>
      </Card>
      {creating ? <RuleDialog onClose={() => setCreating(false)} /> : null}
    </>
  );
}

function Calculator({ rules }: { rules: TaxRule[] }) {
  const { t } = useI18n();
  const { tz } = useOrgFormat();
  const toast = useToast();
  const choices = [...new Set(rules.map((r) => `${r.country_code}|${r.regime}|${r.currency}`))];
  const [f, setF] = useState({ rule: choices[0], amount: "", on: todayIn(tz), filing: false });
  const amount = parseAmount(f.amount, f.rule.split("|")[2]);
  const calc = useMutation({
    mutationFn: () => {
      const [country_code, regime, currency] = f.rule.split("|");
      return post<TaxCalculateOut>("finance/tax/calculate", { country_code, regime, currency, amount_minor: amount, on_date: f.on, official_filing: f.filing });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const set = (patch: Partial<typeof f>) => { setF({ ...f, ...patch }); calc.reset(); };
  const out = calc.data;
  return (
    <Card title={t("finance.tax")}>
      <div className="finance-tax-grid">
      <div className="stack">
      <SelectInput label={t("finance.jurisdiction")} value={f.rule} onChange={(e) => set({ rule: e.target.value })}>
        {choices.map((c) => <option key={c} value={c}>{c.split("|").join(" · ")}</option>)}
      </SelectInput>
      <TextInput label={t("finance.amountIn", { currency: f.rule.split("|")[2] })} inputMode="decimal" value={f.amount}
        onChange={(e) => set({ amount: e.target.value })} error={f.amount && amount === null ? t("finance.amountInvalid") : null} />
      <TextInput label={t("finance.onDate")} type="date" value={f.on} onChange={(e) => set({ on: e.target.value })} />
      <label className="check"><input type="checkbox" checked={f.filing} onChange={(e) => set({ filing: e.target.checked })} /> {t("finance.officialFiling")}</label>
      <Button variant="primary" disabled={amount === null || !f.on} busy={calc.isPending} onClick={() => calc.mutate()}>{t("finance.calculate")}</Button>
      </div>
      {out ? (
        <div role="status" className="finance-tax-result">
          {!out.is_verified_legal ? <div className="notice warn">{t("finance.taxDisclaimer")}</div> : null}
          <dl className="dl">
            <dt>{t("finance.taxable")}</dt><dd><Money minor={out.taxable_minor} currency={out.currency} /></dd>
            <dt>{t("finance.taxAmount")}</dt><dd><Money minor={out.tax_minor} currency={out.currency} /></dd>
            <dt>{t("finance.total")}</dt><dd><Money minor={out.total_minor} currency={out.currency} /></dd>
          </dl>
        </div>
      ) : null}
      </div>
    </Card>
  );
}

function RuleDialog({ onClose }: { onClose: () => void }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const { currency, tz } = useOrgFormat();
  const [f, setF] = useState({ country: "UA", regime: "", name: "", from: todayIn(tz), to: "", rate: "", fee: "0", verified: false, source: "" });
  const fee = parseNonNegative(f.fee, currency);
  const rate = f.rate.trim().replace(",", ".");
  const rateOk = /^\d{1,3}(\.\d{1,4})?$/.test(rate) && Number(rate) <= 100;
  const periodBad = !!f.to && f.to <= f.from;
  const save = useMutation({
    mutationFn: () => post("finance/tax-rules", {
      country_code: f.country.toUpperCase(), regime: f.regime.trim(), name: f.name.trim(), effective_from: f.from, effective_to: f.to || null,
      rate_percent: rate, fixed_fee_minor: fee, currency, is_verified_legal: f.verified, legal_source: f.source.trim() || null,
    }),
    onSuccess: () => { toast(t("common.saved")); void qc.invalidateQueries({ queryKey: ["finance", "tax-rules"] }); onClose(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const ok = /^[A-Za-z]{2}$/.test(f.country) && /^[A-Za-z0-9_.-]+$/.test(f.regime.trim()) && !!f.name.trim() && !!f.from && rateOk && fee !== null
    && !periodBad && (!f.verified || !!f.source.trim());
  return (
    <Dialog open title={t("finance.newTaxRule")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!ok} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button>
      </>
    }>
      <TextInput label={t("finance.name")} required value={f.name} maxLength={200} onChange={(e) => setF({ ...f, name: e.target.value })} />
      <TextInput label={t("finance.country")} required value={f.country} maxLength={2} onChange={(e) => setF({ ...f, country: e.target.value })} />
      <TextInput label={t("finance.regime")} hint={t("finance.regimeHint")} required value={f.regime} maxLength={64} onChange={(e) => setF({ ...f, regime: e.target.value })} />
      <TextInput label={t("finance.ratePercent")} required inputMode="decimal" value={f.rate} onChange={(e) => setF({ ...f, rate: e.target.value })}
        error={f.rate && !rateOk ? t("finance.rateInvalid") : null} />
      <TextInput label={t("finance.fixedFeeIn", { currency })} inputMode="decimal" value={f.fee} onChange={(e) => setF({ ...f, fee: e.target.value })}
        error={fee === null ? t("finance.amountInvalid") : null} />
      <TextInput label={t("finance.effectiveFrom")} required type="date" value={f.from} onChange={(e) => setF({ ...f, from: e.target.value })} />
      <TextInput label={t("finance.effectiveTo")} type="date" value={f.to} onChange={(e) => setF({ ...f, to: e.target.value })}
        error={periodBad ? t("finance.periodInvalid") : null} />
      <label className="check"><input type="checkbox" checked={f.verified} onChange={(e) => setF({ ...f, verified: e.target.checked })} /> {t("finance.verifiedCheckbox")}</label>
      <TextInput label={t("finance.legalSource")} required={f.verified} value={f.source} maxLength={500} onChange={(e) => setF({ ...f, source: e.target.value })} />
    </Dialog>
  );
}
