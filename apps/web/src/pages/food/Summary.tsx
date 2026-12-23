import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { downloadFile, errorMessage, get, post } from "../../api/client";
import type { FoodSession, FoodSummary, Member, Page } from "../../api/types";
import { useI18n, type MessageKey } from "../../i18n";
import { Money } from "../../ui/format";
import { Badge, Button, Card, DataTable, Dialog, Query, SelectInput, Stat, TextInput, useToast } from "../../ui/ui";
import { parseAmount, parseSigned, useIdempotencyKey } from "../finance/amount";

type Group = FoodSummary["groups"][number];
type Line = Group["lines"][number] & { notes?: string[] };
type Action = "submit" | "confirm" | "substitute" | "deliver" | "partial-deliver" | "fail" | "refund" | "keep" | "drop";

const LABEL: Record<Action, MessageKey> = {
  submit: "food.submit", confirm: "food.confirm", substitute: "food.substitute", deliver: "food.deliver",
  "partial-deliver": "food.partialDeliver", fail: "food.fail", refund: "food.refund", keep: "food.keep", drop: "food.drop",
};

/** Which vendor-order actions the server accepts, from the session and group statuses. */
export function groupActions(session: string, group: string): Action[] {
  switch (group) {
    case "PENDING":
      if (session === "LOCKED") return ["drop"];
      return session === "READY_FOR_SUBMISSION" || session === "SUBMITTED" ? ["submit"] : [];
    case "INELIGIBLE": return session === "LOCKED" ? ["keep", "drop"] : [];
    case "SUBMITTED": return ["confirm", "substitute", "fail"];
    case "CONFIRMED": return ["deliver", "partial-deliver", "substitute", "fail"];
    case "DELIVERED":
    case "PARTIALLY_DELIVERED":
    case "FAILED": return ["refund"];
    default: return [];
  }
}

export function SummaryCard({ fs }: { fs: FoodSession }) {
  const { t } = useI18n();
  const toast = useToast();
  const [doing, setDoing] = useState<{ group: Group; action: Action } | null>(null);
  const q = useQuery({ queryKey: ["food", "summary", fs.id], queryFn: () => get<FoodSummary>(`food/sessions/${fs.id}/summary`) });
  const members = useQuery({ queryKey: ["members", "all"], queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }) });
  const name = (id: string) => members.data?.items.find((m) => m.user_id === id)?.full_name ?? id;
  const csv = async (g: Group) => {
    try {
      await downloadFile(`food/groups/${g.id}/export.csv`, `${fs.title}-${g.vendor_name}.csv`);
    } catch (e) {
      toast(errorMessage(e), "bad");
    }
  };
  return (
    <Card className="food-summary-card" title={t("food.summary")}>
      <Query q={q}>
        {(sm) => (
          <>
            <div className="food-metrics">
              <Stat label={t("food.participants")} value={sm.participants_total} />
              <Stat label={t("food.total")} value={<Money minor={sm.total_minor} currency={fs.currency} />} />
              <Stat label={t("food.companyPays")} value={<Money minor={sm.company_total_minor} currency={fs.currency} />} />
              <Stat label={t("food.employeesPay")} value={<Money minor={sm.employee_total_minor} currency={fs.currency} />} />
            </div>
            {sm.company_total_minor >= 0 && sm.employee_total_minor >= 0 && sm.company_total_minor + sm.employee_total_minor > 0 ? (
              <div className="food-cost-split" aria-hidden="true">
                <span className="food-cost-company" style={{ flexGrow: sm.company_total_minor }} />
                <span className="food-cost-employees" style={{ flexGrow: sm.employee_total_minor }} />
              </div>
            ) : null}
            {sm.groups.map((g) => (
              <section key={g.vendor_id} className="subcard food-group-card" aria-label={g.vendor_name}>
                <div className="row between food-group-heading">
                  <strong>{g.vendor_name} <Badge value={g.status} /></strong>
                  <span className="row">
                    {g.id ? groupActions(sm.session.status, g.status).map((a) => (
                      <Button key={a} variant={a === "drop" || a === "fail" ? "danger" : "secondary"} onClick={() => setDoing({ group: g, action: a })}>{t(LABEL[a])}</Button>
                    )) : null}
                    {g.id ? <Button variant="ghost" onClick={() => void csv(g)}>{t("common.exportCsv")}</Button> : null}
                  </span>
                </div>
                {g.ineligible_reasons.length ? <div className="notice warn small">{g.ineligible_reasons.join("; ")}</div> : null}
                {g.external_ref ? <p className="small muted">{t("food.externalRef")}: {g.external_ref}</p> : null}
                {g.delivered_amount_minor != null ? <p className="small">{t("food.deliveredAmount")}: <Money minor={g.delivered_amount_minor} currency={fs.currency} /></p> : null}
                {g.refund_minor ? <p className="small">{t("food.refunded")}: <Money minor={g.refund_minor} currency={fs.currency} /></p> : null}
                <DataTable caption={g.vendor_name} rows={g.lines as Line[]} rowKey={(l) => `${l.menu_item_id}-${l.unit_price_minor}`} columns={[
                  { header: t("food.item"), cell: (l) => <>{l.name}{(l.notes ?? []).map((n, i) => <div key={i} className="small muted">{n}</div>)}</> },
                  { header: t("food.quantity"), numeric: true, cell: (l) => l.quantity },
                  { header: t("food.total"), numeric: true, cell: (l) => <Money minor={l.total_minor} currency={fs.currency} /> },
                ]} />
                <p className="row between small"><span>{t("food.deliveryFee")}</span><Money minor={g.delivery_fee_minor} currency={fs.currency} /></p>
              </section>
            ))}
            {sm.participants.length ? (
              <DataTable caption={t("food.participants")} rows={sm.participants} rowKey={(p) => p.user_id} columns={[
                { header: t("food.person"), cell: (p) => name(p.user_id) },
                { header: t("food.total"), numeric: true, cell: (p) => <Money minor={p.total_minor} currency={fs.currency} /> },
                { header: t("food.companyPays"), numeric: true, cell: (p) => <Money minor={p.company_pays_minor} currency={fs.currency} /> },
                { header: t("food.employeesPay"), numeric: true, cell: (p) => <Money minor={p.employee_pays_minor} currency={fs.currency} /> },
              ]} />
            ) : null}
          </>
        )}
      </Query>
      {doing ? <GroupDialog fs={fs} group={doing.group} action={doing.action} onClose={() => setDoing(null)} /> : null}
    </Card>
  );
}

function GroupDialog({ fs, group, action, onClose }: { fs: FoodSession; group: Group; action: Action; onClose: () => void }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [f, setF] = useState({ note: "", ref: "", amount: "", original: group.lines[0]?.menu_item_id ?? "", name: "", delta: "" });
  const planned = group.subtotal_minor + group.delivery_fee_minor;
  const refundable = (group.delivered_amount_minor ?? planned) - group.refund_minor;
  const amount = parseAmount(f.amount, fs.currency);
  const delivered = f.amount.trim() === "0" ? 0 : amount;
  const delta = f.delta.trim() === "" || f.delta.trim() === "0" ? 0 : parseSigned(f.delta, fs.currency);
  let body: Record<string, unknown> = { note: f.note.trim() || null };
  let ok = true;
  let amountError: string | null = null;
  if (action === "confirm") body = { ...body, external_ref: f.ref.trim() || null };
  if (action === "substitute") {
    body = { ...body, original_menu_item_id: f.original, substitute_name: f.name.trim(), price_delta_minor: delta };
    ok = !!f.original && !!f.name.trim() && delta !== null;
  }
  if (action === "partial-deliver") {
    body = { ...body, delivered_amount_minor: delivered };
    ok = delivered !== null && delivered <= planned;
    if (f.amount && !ok) amountError = t("food.amountTooHigh");
  }
  if (action === "refund") {
    body = { ...body, refund_minor: amount };
    ok = amount !== null && amount <= refundable;
    if (f.amount && !ok) amountError = t("food.amountTooHigh");
  }
  const keyFor = useIdempotencyKey(`food-${action}`);
  const run = useMutation({
    mutationFn: () => post(`food/groups/${group.id}/${action}`, body, action === "refund" || action === "substitute"
      ? { headers: { "Idempotency-Key": keyFor(body) } } : undefined),
    onSuccess: () => { toast(t("food.updated")); onClose(); void qc.invalidateQueries({ queryKey: ["food"] }); },
    onError: (e) => { toast(errorMessage(e), "bad"); void qc.invalidateQueries({ queryKey: ["food", "summary", fs.id] }); },
  });
  return (
    <Dialog open title={`${t(LABEL[action])}: ${group.vendor_name}`} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant={action === "drop" || action === "fail" ? "danger" : "primary"} disabled={!ok} busy={run.isPending} onClick={() => run.mutate()}>{t("common.confirm")}</Button>
      </>
    }>
      {action === "submit" ? <p>{t("food.submitHint")}</p> : null}
      {action === "confirm" ? (
        <>
          <p>{t("food.confirmHint")}</p>
          <TextInput label={t("food.externalRef")} value={f.ref} maxLength={120} onChange={(e) => setF({ ...f, ref: e.target.value })} />
        </>
      ) : null}
      {action === "drop" ? <p>{t("food.dropHint")}</p> : null}
      {action === "substitute" ? (
        <>
          <SelectInput label={t("food.originalItem")} value={f.original} onChange={(e) => setF({ ...f, original: e.target.value })}>
            {group.lines.map((l) => <option key={l.menu_item_id} value={l.menu_item_id}>{l.name}</option>)}
          </SelectInput>
          <TextInput label={t("food.substituteName")} required value={f.name} maxLength={200} onChange={(e) => setF({ ...f, name: e.target.value })} />
          <TextInput label={t("food.priceDelta", { currency: fs.currency })} hint={t("food.priceDeltaHint")} inputMode="decimal" value={f.delta}
            onChange={(e) => setF({ ...f, delta: e.target.value })} error={delta === null ? t("food.priceInvalid") : null} />
        </>
      ) : null}
      {action === "partial-deliver" || action === "refund" ? (
        <TextInput label={t(action === "refund" ? "food.refundAmount" : "food.deliveredAmountIn", { currency: fs.currency })} required inputMode="decimal"
          value={f.amount} onChange={(e) => setF({ ...f, amount: e.target.value })} error={amountError} />
      ) : null}
      <TextInput label={t("food.note")} value={f.note} maxLength={500} onChange={(e) => setF({ ...f, note: e.target.value })} />
    </Dialog>
  );
}
