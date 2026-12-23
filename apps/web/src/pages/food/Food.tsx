import "./Food.css";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { errorMessage, get, post } from "../../api/client";
import type { Category, Department, FoodSession, Vendor } from "../../api/types";
import { toggled } from "../../app/lists";
import { useOrgFormat, useSession } from "../../app/session";
import { zonedToIso } from "../../app/time";
import { enumLabel, formatNumber, useI18n, type MessageKey } from "../../i18n";
import { DateTime, Money } from "../../ui/format";
import {
  Badge, Button, Card, ConfirmButton, Dialog, ErrorState, Loading, PageHeader, Query, SelectInput, Stat, TextInput, useToast,
} from "../../ui/ui";
import { parseAmount, useIdempotencyKey } from "../finance/amount";
import { MyOrderEditor } from "./Order";
import { SummaryCard } from "./Summary";

export { cartToLines, MyOrderEditor } from "./Order";

const STATUSES = ["OPEN", "LOCKED", "PENDING_APPROVAL", "READY_FOR_SUBMISSION", "SUBMITTED", "COMPLETED", "CANCELLED"];
const FUNDING: Record<string, MessageKey> = { EMPLOYEE: "food.fundEmployee", COMPANY: "food.fundCompany", MIXED: "food.fundMixed" };

export function FoodList() {
  const { t, locale } = useI18n();
  const s = useSession();
  const [status, setStatus] = useState("OPEN");
  const [creating, setCreating] = useState(false);
  const q = useQuery({
    queryKey: ["food", "sessions", status],
    queryFn: () => get<FoodSession[]>("food/sessions", { status: status || undefined }),
  });
  return (
    <div className="food-workspace">
      <PageHeader title={t("food.title")}
        actions={
          <>
            {s.can("food.manage_vendors") ? <Link className="page-link" to="/food/vendors">{t("food.vendorsMenus")}</Link> : null}
            {s.can("food.create_session") ? <Button variant="primary" onClick={() => setCreating(true)}>{t("food.newSession")}</Button> : null}
          </>
        } />
      {q.data ? (
        <section className="food-metrics" aria-label={t("food.orderOverview")}>
          <Stat label={t("food.matchingOrders")} value={formatNumber(q.data.length, locale)} />
          <Stat label={t("food.openForOrders")} value={formatNumber(q.data.filter((f) => f.status === "OPEN" && new Date(f.deadline_at) > new Date()).length, locale)} />
        </section>
      ) : null}
      <Card title={t("food.orders")}>
        <div className="food-list-tools"><SelectInput label={t("common.status")} value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">{t("common.all")}</option>
          {STATUSES.map((x) => <option key={x} value={x}>{enumLabel(x, locale)}</option>)}
        </SelectInput></div>
        <Query q={q} empty={(d) => d.length === 0}>
          {(rows) => (
            <ul className="food-session-grid">
              {rows.map((f) => (
                <li key={f.id} className="food-session-card">
                  <div className="food-card-heading">
                    <span className="food-card-mark" aria-hidden="true">{f.title.trim().slice(0, 1).toUpperCase()}</span>
                    <Badge value={f.status} />
                  </div>
                  <Link className="food-card-title" to={`/food/${f.id}`}>{f.title}</Link>
                  <dl className="food-meta">
                    <dt>{t("food.deadline")}</dt><dd><DateTime iso={f.deadline_at} /></dd>
                    {f.delivery_at ? <><dt>{t("food.deliveryAt")}</dt><dd><DateTime iso={f.delivery_at} /></dd></> : null}
                    <dt>{t("food.funding")}</dt><dd>{t(FUNDING[f.funding] ?? "food.fundEmployee")}</dd>
                    <dt>{t("food.vendors")}</dt><dd>{formatNumber(f.vendor_ids.length, locale)}</dd>
                    {f.threshold_percent != null ? <><dt>{t("food.threshold")}</dt><dd>{formatNumber(f.threshold_percent / 100, locale, { style: "percent" })}</dd></> : null}
                  </dl>
                  {f.status === "OPEN" && new Date(f.deadline_at) <= new Date() ? <p className="small food-deadline-warning">{t("food.deadlinePassed")}</p> : null}
                </li>
              ))}
            </ul>
          )}
        </Query>
      </Card>
      {creating ? <NewSession onClose={() => setCreating(false)} /> : null}
    </div>
  );
}

function NewSession({ onClose }: { onClose: () => void }) {
  const { t } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const { tz, currency } = useOrgFormat();
  const financeOn = s.moduleOn("finance");
  const vendors = useQuery({ queryKey: ["food", "vendors"], queryFn: () => get<Vendor[]>("food/vendors") });
  const departments = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments") });
  const categories = useQuery({ queryKey: ["finance", "categories"], queryFn: () => get<Category[]>("finance/categories"), enabled: financeOn });
  const [f, setF] = useState({
    title: "", vendorIds: [] as string[], funding: "EMPLOYEE", allowance: "", threshold: "", deadline: "", delivery: "",
    department: "", category: "",
  });
  const keyFor = useIdempotencyKey("food");
  const allowance = parseAmount(f.allowance, currency);
  const threshold = f.threshold === "" ? null : Number(f.threshold);
  const thresholdBad = threshold !== null && !(Number.isInteger(threshold) && threshold >= 1 && threshold <= 100);
  const deadlineBad = !!f.deadline && new Date(zonedToIso(f.deadline, tz)) <= new Date();
  const deliveryBad = !!f.delivery && !!f.deadline && f.delivery < f.deadline;
  const create = useMutation({
    mutationFn: () => {
      const body = {
        title: f.title.trim(), vendor_ids: f.vendorIds, vendor_policy: f.vendorIds.length > 1 ? "MULTIPLE" : "SINGLE",
        funding: f.funding, deadline_at: zonedToIso(f.deadline, tz),
        company_allowance_minor: f.funding === "MIXED" ? allowance : null,
        delivery_at: f.delivery ? zonedToIso(f.delivery, tz) : null,
        threshold_percent: threshold,
        audience: f.department ? "DEPARTMENT" : "ORGANIZATION", department_id: f.department || null,
        finance_category_id: f.funding !== "EMPLOYEE" && f.category ? f.category : null,
      };
      return post<FoodSession>("food/sessions", body, { headers: { "Idempotency-Key": keyFor(body) } });
    },
    onSuccess: () => { toast(t("food.sessionOpened")); void qc.invalidateQueries({ queryKey: ["food"] }); onClose(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const ok = !!f.title.trim() && f.vendorIds.length > 0 && !!f.deadline && (f.funding !== "MIXED" || allowance !== null)
    && !thresholdBad && !deadlineBad && !deliveryBad;
  return (
    <Dialog open title={t("food.newSession")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!ok} busy={create.isPending} onClick={() => create.mutate()}>{t("food.openOrdering")}</Button>
      </>
    }>
      <TextInput label={t("food.sessionTitle")} required value={f.title} maxLength={200} onChange={(e) => setF({ ...f, title: e.target.value })} />
      <fieldset>
        <legend>{t("food.vendors")}</legend>
        {vendors.isPending ? <Loading /> : null}
        {vendors.error ? <ErrorState error={vendors.error} onRetry={() => vendors.refetch()} /> : null}
        {vendors.data?.length === 0 ? <p className="muted">{t("food.noVendors")}</p> : null}
        {(vendors.data ?? []).map((v) => (
          <label key={v.id} className="check">
            <input type="checkbox" checked={f.vendorIds.includes(v.id)}
              onChange={() => setF({ ...f, vendorIds: toggled(f.vendorIds, v.id) })} />
            {v.name}{" "}
            <span className="muted small">{t("food.minOrder")}: <Money minor={v.min_order_minor} currency={v.currency} />, {t("food.deliveryFee")}: <Money minor={v.delivery_fee_minor} currency={v.currency} /></span>
          </label>
        ))}
      </fieldset>
      <SelectInput label={t("food.funding")} value={f.funding} onChange={(e) => setF({ ...f, funding: e.target.value })}>
        {Object.entries(FUNDING).map(([value, key]) => <option key={value} value={value}>{t(key)}</option>)}
      </SelectInput>
      {f.funding === "MIXED" ? (
        <TextInput label={t("food.allowance", { currency })} required inputMode="decimal" value={f.allowance}
          onChange={(e) => setF({ ...f, allowance: e.target.value })} error={f.allowance && allowance === null ? t("food.priceInvalid") : null} />
      ) : null}
      {f.funding !== "EMPLOYEE" && financeOn ? (
        <SelectInput label={t("food.financeCategory")} value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })}>
          <option value="">—</option>
          {(categories.data ?? []).filter((c) => !c.archived).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </SelectInput>
      ) : null}
      <SelectInput label={t("food.audience")} value={f.department} onChange={(e) => setF({ ...f, department: e.target.value })}>
        <option value="">{t("food.everyone")}</option>
        {(departments.data ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
      </SelectInput>
      <TextInput label={t("food.deadlineIn", { tz })} required type="datetime-local" value={f.deadline} onChange={(e) => setF({ ...f, deadline: e.target.value })}
        error={deadlineBad ? t("food.deadlineInvalid") : null} />
      <TextInput label={t("food.deliveryIn", { tz })} type="datetime-local" value={f.delivery} onChange={(e) => setF({ ...f, delivery: e.target.value })}
        error={deliveryBad ? t("food.deliveryInvalid") : null} />
      <TextInput label={t("food.threshold")} hint={t("food.thresholdHint")} type="number" min={1} max={100} value={f.threshold}
        onChange={(e) => setF({ ...f, threshold: e.target.value })} error={thresholdBad ? t("food.thresholdInvalid") : null} />
    </Dialog>
  );
}

export function FoodSessionPage() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: ["food", "session", id], queryFn: () => get<FoodSession>(`food/sessions/${id}`) });
  return <Query q={q}>{(fs) => <SessionView fs={fs} />}</Query>;
}

function SessionView({ fs }: { fs: FoodSession }) {
  const { t, locale } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const manage = fs.organizer_user_id === s.me.user.id || s.canOrgWide("food.manage_session");
  const open = fs.status === "OPEN" && new Date(fs.deadline_at) > new Date();
  const act = useMutation({
    mutationFn: (a: "close" | "finalize" | "cancel") => post<FoodSession>(`food/sessions/${fs.id}/${a}`),
    onSuccess: (u) => {
      qc.setQueryData(["food", "session", fs.id], u);
      void qc.invalidateQueries({ queryKey: ["food"] });
      toast(t("food.statusNow", { status: enumLabel(u.status, locale) }));
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <div className="food-workspace">
      <Link className="domain-back page-link" to="/food">← {t("food.title")}</Link>
      <PageHeader title={fs.title} actions={manage ? (
        <>
          {fs.status === "OPEN" ? <ConfirmButton variant="secondary" message={t("food.closeConfirm")} busy={act.isPending} onConfirm={() => act.mutate("close")}>{t("food.close")}</ConfirmButton> : null}
          {fs.status === "LOCKED" || (fs.status === "PENDING_APPROVAL" && !s.moduleOn("finance")) ? <Button variant="primary" onClick={() => act.mutate("finalize")} busy={act.isPending}>{t("food.finalize")}</Button> : null}
          {["OPEN", "LOCKED", "PENDING_APPROVAL", "READY_FOR_SUBMISSION"].includes(fs.status)
            ? <ConfirmButton message={t("food.cancelConfirm")} onConfirm={() => act.mutate("cancel")}>{t("food.cancelSession")}</ConfirmButton> : null}
        </>
      ) : null}>
        <div className="food-session-subhead"><Badge value={fs.status} />
          <span className="muted">{t("food.deadline")}: <DateTime iso={fs.deadline_at} /></span>
          {fs.delivery_at ? <span className="muted">{t("food.deliveryAt")}: <DateTime iso={fs.delivery_at} /></span> : null}
          <span className="muted">{t("food.funding")}: {t(FUNDING[fs.funding] ?? "food.fundEmployee")}
            {fs.company_allowance_minor != null ? <> (<Money minor={fs.company_allowance_minor} currency={fs.currency} />)</> : null}</span>
          {fs.finance_request_id ? <Link to={`/finance/${fs.finance_request_id}`}>{t("food.financeRequest")}</Link> : null}
        </div>
      </PageHeader>
      {fs.status_reason ? <div className="notice warn">{fs.status_reason}</div> : null}
      {!open && fs.status === "OPEN" ? <div className="notice warn">{t("food.deadlinePassed")}</div> : null}
      <MyOrderEditor fs={fs} editable={open} showSummary={manage} />
      {manage ? <div id="food-order-summary" tabIndex={-1} className="food-jump-target" role="region" aria-label={t("food.summary")}><SummaryCard fs={fs} /></div> : null}
    </div>
  );
}
