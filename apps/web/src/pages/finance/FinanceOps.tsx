import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post } from "../../api/client";
import type { CostCenter, ExchangeRate, FinanceRequest, Invoice, Page, Project } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { todayIn } from "../../app/time";
import { formatNumber, useI18n } from "../../i18n";
import { DateOnly, Money } from "../../ui/format";
import { Badge, Button, Card, ConfirmButton, DataTable, Pagination, Query, SelectInput, Stat, TextInput, useToast } from "../../ui/ui";
import { parseAmount } from "./amount";

const LIMIT = 20;

export function FinanceOps() {
  const { t, locale } = useI18n();
  const s = useSession();
  const { tz, currency } = useOrgFormat();
  const qc = useQueryClient();
  const toast = useToast();
  const manage = s.can("finance.manage_policies");

  const ccQ = useQuery({ queryKey: ["finance", "cost-centers"], queryFn: () => get<CostCenter[]>("finance/cost-centers") });
  const projQ = useQuery({ queryKey: ["finance", "projects"], queryFn: () => get<Project[]>("finance/projects") });
  const [invOffset, setInvOffset] = useState(0);
  const [fxOffset, setFxOffset] = useState(0);
  const invQ = useQuery({
    queryKey: ["finance", "invoices", invOffset],
    queryFn: () => get<Page<Invoice>>("finance/invoices", { limit: LIMIT, offset: invOffset }),
  });
  const fxQ = useQuery({
    queryKey: ["finance", "fx", fxOffset],
    queryFn: () => get<Page<ExchangeRate>>("finance/exchange-rates", { limit: LIMIT, offset: fxOffset }),
  });

  const [cc, setCc] = useState({ code: "", name: "" });
  const [proj, setProj] = useState({ code: "", name: "" });
  const [inv, setInv] = useState({ number: "", vendor: "", amount: "", issued: todayIn(tz), due: "", request: "" });
  const purchases = useQuery({
    queryKey: ["finance", "requests", "payable"],
    queryFn: async () => (await get<Page<FinanceRequest>>("finance/requests", { status: "APPROVED", limit: 100 })).items
      .filter((r) => r.kind === "PURCHASE"),
    enabled: manage,
  });
  const chosen = purchases.data?.find((r) => r.id === inv.request);
  const invCurrency = chosen?.currency ?? currency;
  const [fx, setFx] = useState({ from: "", to: currency, rate: "", date: todayIn(tz), source: "" });

  const addCc = useMutation({
    mutationFn: () => post("finance/cost-centers", { code: cc.code.trim(), name: cc.name.trim() }),
    onSuccess: () => { toast(t("common.saved")); setCc({ code: "", name: "" }); void qc.invalidateQueries({ queryKey: ["finance", "cost-centers"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const addProj = useMutation({
    mutationFn: () => post("finance/projects", { code: proj.code.trim(), name: proj.name.trim() }),
    onSuccess: () => { toast(t("common.saved")); setProj({ code: "", name: "" }); void qc.invalidateQueries({ queryKey: ["finance", "projects"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const invAmt = parseAmount(inv.amount, invCurrency);
  const dueBad = !!inv.due && inv.due < inv.issued;
  const addInv = useMutation({
    mutationFn: () => post("finance/invoices", {
      invoice_number: inv.number.trim(), vendor_name: inv.vendor.trim(),
      amount_minor: invAmt, currency: invCurrency, issue_date: inv.issued, due_date: inv.due || null,
      request_id: chosen?.id ?? null,
    }),
    onSuccess: () => { toast(t("common.saved")); setInv({ number: "", vendor: "", amount: "", issued: todayIn(tz), due: "", request: "" }); void qc.invalidateQueries({ queryKey: ["finance", "invoices"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const invTransition = useMutation({
    mutationFn: ({ id, status }: { id: string; status: string }) => post(`finance/invoices/${id}/transition`, { status }),
    onSuccess: () => { toast(t("common.saved")); void qc.invalidateQueries({ queryKey: ["finance"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const invReconcile = useMutation({
    mutationFn: (id: string) => post(`finance/invoices/${id}/reconcile`, {}),
    onSuccess: () => { toast(t("finance.reconciled")); void qc.invalidateQueries({ queryKey: ["finance", "invoices"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const addFx = useMutation({
    mutationFn: () => post("finance/exchange-rates", {
      base_currency: fx.from.trim().toUpperCase(), quote_currency: fx.to.trim().toUpperCase(),
      rate: fx.rate.trim().replace(",", "."), effective_date: fx.date, source: fx.source.trim() || undefined,
    }),
    onSuccess: () => { toast(t("common.saved")); void qc.invalidateQueries({ queryKey: ["finance", "fx"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  return (
    <div className="stack">
      {invQ.data ? (
        <section className="finance-metrics" aria-label={t("finance.invoices")}>
          <Stat label={t("finance.invoices")} value={formatNumber(invQ.data.total, locale)} />
          <Stat label={t("finance.pageRequests")} value={formatNumber(invQ.data.items.length, locale)} />
        </section>
      ) : null}
      <Card title={t("finance.invoices")}>
        <div className="stack">
          <Query q={invQ} empty={(d) => d.items.length === 0}>
            {(d) => (
              <>
              <DataTable caption={t("finance.invoices")} rows={d.items} rowKey={(x) => x.id} columns={[
                { header: t("finance.invoiceNumber"), cell: (x) => x.invoice_number },
                { header: t("finance.vendorName"), cell: (x) => x.vendor_name },
                { header: t("finance.amount"), numeric: true, cell: (x) => <Money minor={x.amount_minor} currency={x.currency} /> },
                { header: t("finance.issuedOn"), cell: (x) => <DateOnly iso={x.issue_date} /> },
                { header: t("finance.dueOn"), cell: (x) => <DateOnly iso={x.due_date} /> },
                { header: t("common.status"), cell: (x) => <Badge value={x.status} /> },
                { header: t("finance.reconciliationStatus"), cell: (x) => <Badge value={x.reconciled_at ? "RECONCILED" : "UNRECONCILED"} /> },
                ...(manage ? [{
                  header: t("common.actions"),
                  cell: (x: Invoice) => (
                    <span className="row">
                      {x.status === "RECEIVED" || x.status === "DISPUTED" ? <Button variant="ghost" onClick={() => invTransition.mutate({ id: x.id, status: "APPROVED" })}>{t("common.approve")}</Button> : null}
                      {x.status === "APPROVED" ? <Button variant="ghost" onClick={() => invTransition.mutate({ id: x.id, status: "PAID" })}>{t("finance.markPaid")}</Button> : null}
                      {x.status === "PAID" && !x.reconciled_at ? <Button variant="ghost" onClick={() => invReconcile.mutate(x.id)}>{t("finance.reconcile")}</Button> : null}
                      {x.status !== "PAID" && x.status !== "VOID" ? (
                        <ConfirmButton message={t("finance.voidConfirm", { number: x.invoice_number })}
                          onConfirm={() => invTransition.mutate({ id: x.id, status: "VOID" })}>{t("finance.void")}</ConfirmButton>
                      ) : null}
                    </span>
                  ),
                }] : []),
              ]} />
              <Pagination total={d.total} limit={LIMIT} offset={invOffset} onChange={setInvOffset} />
              </>
            )}
          </Query>
          {manage ? (
            <div className="form-row finance-inline-form">
              <TextInput label={t("finance.invoiceNumber")} value={inv.number} onChange={(e) => setInv({ ...inv, number: e.target.value })} />
              <TextInput label={t("finance.vendorName")} value={inv.vendor} onChange={(e) => setInv({ ...inv, vendor: e.target.value })} />
              <TextInput label={`${t("finance.amount")} (${invCurrency})`} inputMode="decimal" value={inv.amount} onChange={(e) => setInv({ ...inv, amount: e.target.value })} />
              <SelectInput label={t("finance.invoiceRequest")} hint={t("finance.invoiceRequestHint")} value={inv.request}
                onChange={(e) => setInv({ ...inv, request: e.target.value })}>
                <option value="">{t("common.none")}</option>
                {(purchases.data ?? []).map((r) => <option key={r.id} value={r.id}>{r.title}</option>)}
              </SelectInput>
              <TextInput label={t("finance.issuedOn")} type="date" value={inv.issued} onChange={(e) => setInv({ ...inv, issued: e.target.value })} />
              <TextInput label={t("finance.dueOn")} type="date" value={inv.due} onChange={(e) => setInv({ ...inv, due: e.target.value })}
                error={dueBad ? t("finance.dueInvalid") : null} />
              <Button variant="primary" disabled={!inv.number.trim() || !inv.vendor.trim() || invAmt === null || !inv.issued || dueBad} busy={addInv.isPending} onClick={() => addInv.mutate()}>
                {t("finance.newInvoice")}
              </Button>
            </div>
          ) : null}
        </div>
      </Card>

      <div className="grid-2">
        <Card title={t("finance.costCenters")}>
          <Query q={ccQ} empty={(r) => r.length === 0}>
            {(rows) => (
              <DataTable caption={t("finance.costCenters")} rows={rows} rowKey={(x) => x.id} columns={[
                { header: t("finance.code"), cell: (x) => x.code },
                { header: t("finance.name"), cell: (x) => x.name },
              ]} />
            )}
          </Query>
          {manage ? (
            <div className="form-row">
              <TextInput label={t("finance.code")} value={cc.code} onChange={(e) => setCc({ ...cc, code: e.target.value })} />
              <TextInput label={t("finance.name")} value={cc.name} onChange={(e) => setCc({ ...cc, name: e.target.value })} />
              <Button variant="primary" disabled={!cc.code.trim() || !cc.name.trim()} busy={addCc.isPending} onClick={() => addCc.mutate()}>
                {t("finance.newCostCenter")}
              </Button>
            </div>
          ) : null}
        </Card>

        <Card title={t("finance.projects")}>
          <Query q={projQ} empty={(r) => r.length === 0}>
            {(rows) => (
              <DataTable caption={t("finance.projects")} rows={rows} rowKey={(x) => x.id} columns={[
                { header: t("finance.code"), cell: (x) => x.code },
                { header: t("finance.name"), cell: (x) => x.name },
              ]} />
            )}
          </Query>
          {manage ? (
            <div className="form-row">
              <TextInput label={t("finance.code")} value={proj.code} onChange={(e) => setProj({ ...proj, code: e.target.value })} />
              <TextInput label={t("finance.name")} value={proj.name} onChange={(e) => setProj({ ...proj, name: e.target.value })} />
              <Button variant="primary" disabled={!proj.code.trim() || !proj.name.trim()} busy={addProj.isPending} onClick={() => addProj.mutate()}>
                {t("finance.newProject")}
              </Button>
            </div>
          ) : null}
        </Card>
      </div>

      <Card title={t("finance.exchangeRates")}>
        <div className="stack">
          <Query q={fxQ} empty={(d) => d.items.length === 0}>
            {(d) => (
              <>
              <DataTable caption={t("finance.exchangeRates")} rows={d.items} rowKey={(x) => x.id} columns={[
                { header: t("finance.fromCurrency"), cell: (x) => x.base_currency },
                { header: t("finance.toCurrency"), cell: (x) => x.quote_currency },
                { header: t("finance.rate"), numeric: true, cell: (x) => x.rate },
                { header: t("finance.effectiveDate"), cell: (x) => <DateOnly iso={x.effective_date} /> },
                { header: t("finance.source"), cell: (x) => x.source || "—" },
              ]} />
              <Pagination total={d.total} limit={LIMIT} offset={fxOffset} onChange={setFxOffset} />
              </>
            )}
          </Query>
          {manage ? (
            <div className="form-row">
              <TextInput label={t("finance.fromCurrency")} maxLength={3} value={fx.from} onChange={(e) => setFx({ ...fx, from: e.target.value })} />
              <TextInput label={t("finance.toCurrency")} maxLength={3} value={fx.to} onChange={(e) => setFx({ ...fx, to: e.target.value })} />
              <TextInput label={t("finance.rate")} value={fx.rate} onChange={(e) => setFx({ ...fx, rate: e.target.value })} />
              <TextInput label={t("finance.effectiveDate")} type="date" value={fx.date} onChange={(e) => setFx({ ...fx, date: e.target.value })} />
              <TextInput label={t("finance.source")} value={fx.source} onChange={(e) => setFx({ ...fx, source: e.target.value })} />
              <Button variant="primary" disabled={!fx.from.trim() || !fx.to.trim() || !fx.rate.trim() || !fx.date} busy={addFx.isPending} onClick={() => addFx.mutate()}>
                {t("finance.newRate")}
              </Button>
            </div>
          ) : null}
        </div>
      </Card>
    </div>
  );
}
