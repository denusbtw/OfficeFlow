import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link, useParams } from "react-router";
import { errorMessage, get, post, put } from "../../api/client";
import type { FoodSession, FoodSummary, Member, MenuItem, MyOrder, Page, Vendor } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { zonedToIso } from "../../app/time";
import { useI18n } from "../../i18n";
import { DateTime, Money } from "../../ui/format";
import {
  Badge, Button, Card, ConfirmButton, Dialog, ErrorState, Loading, PageHeader, Query, SelectInput, TextInput, useToast,
} from "../../ui/ui";

const STATUSES = ["", "OPEN", "LOCKED", "PENDING_APPROVAL", "READY_FOR_SUBMISSION", "SUBMITTED", "COMPLETED", "CANCELLED"];

export function FoodList() {
  const { t } = useI18n();
  const s = useSession();
  const [status, setStatus] = useState("OPEN");
  const [creating, setCreating] = useState(false);
  const q = useQuery({
    queryKey: ["food", "sessions", status],
    queryFn: () => get<FoodSession[]>("food/sessions", { status: status || undefined }),
  });
  return (
    <>
      <PageHeader title={t("food.title")}
        actions={s.can("food.create_session") ? <Button variant="primary" onClick={() => setCreating(true)}>New food order</Button> : null} />
      <Card>
        <label>{t("common.status")}{" "}
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            {STATUSES.map((x) => <option key={x} value={x}>{x ? x.replaceAll("_", " ").toLowerCase() : t("common.all")}</option>)}
          </select>
        </label>
        <Query q={q} empty={(d) => d.length === 0}>
          {(rows) => (
            <ul className="list">
              {rows.map((f) => (
                <li key={f.id} className="row between">
                  <span><Link to={`/food/${f.id}`}>{f.title}</Link> <Badge value={f.status} /></span>
                  <span className="muted small">{t("food.deadline")}: <DateTime iso={f.deadline_at} /> · {f.funding.toLowerCase()}</span>
                </li>
              ))}
            </ul>
          )}
        </Query>
      </Card>
      {creating ? <NewSession onClose={() => setCreating(false)} /> : null}
    </>
  );
}

function NewSession({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { tz, currency } = useOrgFormat();
  const vendors = useQuery({ queryKey: ["food", "vendors"], queryFn: () => get<Vendor[]>("food/vendors") });
  const [f, setF] = useState({ title: "", vendorIds: [] as string[], funding: "EMPLOYEE", allowance: "", deadline: "" });
  const [key] = useState(() => crypto.randomUUID());
  const create = useMutation({
    mutationFn: () => post<FoodSession>("food/sessions", {
      title: f.title.trim(), vendor_ids: f.vendorIds, vendor_policy: f.vendorIds.length > 1 ? "MULTIPLE" : "SINGLE",
      funding: f.funding, deadline_at: zonedToIso(f.deadline, tz),
      company_allowance_minor: f.funding === "MIXED" ? Math.round(Number(f.allowance) * 100) : null,
    }, { headers: { "Idempotency-Key": `food-${key}` } }),
    onSuccess: () => { toast("Food order opened"); void qc.invalidateQueries({ queryKey: ["food"] }); onClose(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const ok = f.title.trim() && f.vendorIds.length && f.deadline && (f.funding !== "MIXED" || Number(f.allowance) > 0);
  return (
    <Dialog open title="New food order" onClose={onClose} footer={
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!ok} busy={create.isPending} onClick={() => create.mutate()}>Open for orders</Button>
      </>
    }>
      <TextInput label="Title" value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} />
      <fieldset>
        <legend>Vendors</legend>
        {vendors.isPending ? <Loading /> : null}
        {(vendors.data ?? []).map((v) => (
          <label key={v.id} className="check">
            <input type="checkbox" checked={f.vendorIds.includes(v.id)}
              onChange={() => setF({ ...f, vendorIds: f.vendorIds.includes(v.id) ? f.vendorIds.filter((x) => x !== v.id) : [...f.vendorIds, v.id] })} />
            {v.name} <span className="muted small">min <Money minor={v.min_order_minor} currency={v.currency} />, delivery <Money minor={v.delivery_fee_minor} currency={v.currency} /></span>
          </label>
        ))}
      </fieldset>
      <SelectInput label="Who pays" value={f.funding} onChange={(e) => setF({ ...f, funding: e.target.value })}>
        <option value="EMPLOYEE">Each employee</option><option value="COMPANY">Company</option><option value="MIXED">Company allowance, rest by employee</option>
      </SelectInput>
      {f.funding === "MIXED" ? <TextInput label={`Allowance per person (${currency})`} type="number" min={0} step="0.01" value={f.allowance} onChange={(e) => setF({ ...f, allowance: e.target.value })} /> : null}
      <TextInput label={`Orders close (${tz})`} type="datetime-local" value={f.deadline} onChange={(e) => setF({ ...f, deadline: e.target.value })} />
    </Dialog>
  );
}

/** Pure helper: cart quantities to the PUT my-order body (zero lines dropped). */
export function cartToLines(cart: Record<string, number>) {
  return Object.entries(cart).filter(([, q]) => q > 0).map(([menu_item_id, quantity]) => ({ menu_item_id, quantity }));
}

export function FoodSessionPage() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: ["food", "session", id], queryFn: () => get<FoodSession>(`food/sessions/${id}`) });
  return <Query q={q}>{(fs) => <SessionView fs={fs} />}</Query>;
}

function SessionView({ fs }: { fs: FoodSession }) {
  const { t } = useI18n();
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
      toast(`Status: ${u.status.replaceAll("_", " ").toLowerCase()}`);
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <>
      <PageHeader title={fs.title} actions={manage ? (
        <>
          {fs.status === "OPEN" ? <Button onClick={() => act.mutate("close")} busy={act.isPending}>Close ordering</Button> : null}
          {fs.status === "LOCKED" ? <Button variant="primary" onClick={() => act.mutate("finalize")} busy={act.isPending}>Finalize</Button> : null}
          {["OPEN", "LOCKED", "PENDING_APPROVAL", "READY_FOR_SUBMISSION"].includes(fs.status)
            ? <ConfirmButton message="Cancel this food order for everyone?" onConfirm={() => act.mutate("cancel")}>Cancel order</ConfirmButton> : null}
        </>
      ) : null}>
        <div className="row"><Badge value={fs.status} />
          <span className="muted">{t("food.deadline")}: <DateTime iso={fs.deadline_at} /></span>
          <span className="muted">Funding: {fs.funding.toLowerCase()}{fs.company_allowance_minor != null ? <> (allowance <Money minor={fs.company_allowance_minor} currency={fs.currency} />)</> : null}</span>
        </div>
      </PageHeader>
      {fs.status_reason ? <div className="notice warn">{fs.status_reason}</div> : null}
      {!open && fs.status === "OPEN" ? <div className="notice warn">The deadline has passed; orders can no longer be changed.</div> : null}
      <MyOrderEditor fs={fs} editable={open} />
      {manage ? <SummaryCard fs={fs} /> : null}
    </>
  );
}

export function MyOrderEditor({ fs, editable }: { fs: FoodSession; editable: boolean }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const vendorIds = fs.vendor_ids ?? [];
  const menus = useQueries({
    queries: vendorIds.map((v) => ({ queryKey: ["food", "menu", v], queryFn: () => get<MenuItem[]>(`food/vendors/${v}/menu`) })),
  });
  const vendors = useQuery({ queryKey: ["food", "vendors"], queryFn: () => get<Vendor[]>("food/vendors") });
  const order = useQuery({ queryKey: ["food", "order", fs.id], queryFn: () => get<MyOrder>(`food/sessions/${fs.id}/my-order`) });
  const saved = useMemo(
    () => Object.fromEntries((order.data?.lines ?? []).map((l) => [l.menu_item_id, l.quantity])),
    [order.data],
  );
  // Unsaved edits on top of the saved order; null = nothing edited (derived, no effect needed).
  const [edits, setCart] = useState<Record<string, number> | null>(null);
  const cart = edits ?? saved;
  const [sharing, setSharing] = useState<MenuItem | null>(null);
  const items = useMemo(() => menus.flatMap((m) => m.data ?? []).filter((i) => i.available), [menus]);
  const total = items.reduce((sum, i) => sum + (cart[i.id] ?? 0) * i.price_minor, 0);
  const dirty = JSON.stringify(cartToLines(cart)) !== JSON.stringify(cartToLines(saved));
  const save = useMutation({
    mutationFn: () => put<MyOrder>(`food/sessions/${fs.id}/my-order`, { lines: cartToLines(cart) }),
    onSuccess: (o) => { qc.setQueryData(["food", "order", fs.id], o); setCart(null); toast("Order saved"); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const vendorName = (id: string) => vendors.data?.find((v) => v.id === id)?.name ?? "";
  if (order.error) return <ErrorState error={order.error} onRetry={() => order.refetch()} />;
  return (
    <div className="grid-2">
      <Card title="Menu">
        {menus.some((m) => m.isPending) ? <Loading /> : null}
        {items.length === 0 && !menus.some((m) => m.isPending) ? <p className="muted">{t("state.empty")}</p> : null}
        <ul className="list">
          {items.map((i) => (
            <li key={i.id} className="row between">
              <span>
                <strong>{i.name}</strong> <span className="muted small">{vendorName(i.vendor_id)} · {i.category}</span>
                {i.dietary_labels.length ? <span className="small"> {i.dietary_labels.map((d) => <span key={d} className="badge badge-info">{d}</span>)}</span> : null}
                <br /><Money minor={i.price_minor} currency={fs.currency} />
              </span>
              {editable ? (
                <span className="row">
                  <label className="sr-only" htmlFor={`q-${i.id}`}>Quantity of {i.name}</label>
                  <input id={`q-${i.id}`} className="qty" type="number" min={0} max={50} value={cart[i.id] ?? 0}
                    onChange={(e) => setCart({ ...cart, [i.id]: Math.max(0, Math.min(50, Number(e.target.value) || 0)) })} />
                  <Button variant="ghost" onClick={() => setSharing(i)}>Share</Button>
                </span>
              ) : null}
            </li>
          ))}
        </ul>
      </Card>
      <Card title={t("food.myOrder")}>
        {order.isPending ? <Loading /> : (
          <>
            <ul className="list">
              {items.filter((i) => (cart[i.id] ?? 0) > 0).map((i) => (
                <li key={i.id} className="row between"><span>{cart[i.id]} × {i.name}</span><Money minor={cart[i.id] * i.price_minor} currency={fs.currency} /></li>
              ))}
              {order.data?.shared.map((sh) => (
                <li key={sh.shared_item_id} className="row between">
                  <span>Shared: {sh.quantity} × {sh.name} <span className="muted small">(weight {sh.weight})</span></span>
                  <Money minor={sh.my_share_minor} currency={fs.currency} />
                </li>
              ))}
            </ul>
            <p className="row between"><strong>Items</strong><strong><Money minor={total + (order.data?.shared.reduce((a, x) => a + x.my_share_minor, 0) ?? 0)} currency={fs.currency} /></strong></p>
            <p className="muted small">Delivery fees and company contributions are split when the order is finalized.</p>
            {editable ? <Button variant="primary" disabled={!dirty} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button> : null}
          </>
        )}
      </Card>
      {sharing ? <ShareDialog fs={fs} item={sharing} onClose={() => setSharing(null)} /> : null}
    </div>
  );
}

function ShareDialog({ fs, item, onClose }: { fs: FoodSession; item: MenuItem; onClose: () => void }) {
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const [who, setWho] = useState<string[]>([s.me.user.id]);
  const [qty, setQty] = useState(1);
  const members = useQuery({ queryKey: ["members", "all"], queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }) });
  const share = useMutation({
    mutationFn: () => post<MyOrder>(`food/sessions/${fs.id}/shared-items`, {
      menu_item_id: item.id, quantity: qty, shares: who.map((user_id) => ({ user_id, weight: 1 })),
    }),
    onSuccess: (o) => { qc.setQueryData(["food", "order", fs.id], o); toast("Shared item added"); onClose(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Dialog open title={`Share ${item.name}`} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={who.length < 2} busy={share.isPending} onClick={() => share.mutate()}>Share</Button>
      </>
    }>
      <TextInput label="Quantity" type="number" min={1} max={20} value={qty} onChange={(e) => setQty(Number(e.target.value) || 1)} />
      <fieldset>
        <legend>Split equally with</legend>
        <div className="scroll">
          {(members.data?.items ?? []).filter((m) => m.status === "ACTIVE").map((m) => (
            <label key={m.user_id} className="check">
              <input type="checkbox" checked={who.includes(m.user_id)} disabled={m.user_id === s.me.user.id}
                onChange={() => setWho(who.includes(m.user_id) ? who.filter((x) => x !== m.user_id) : [...who, m.user_id])} />
              {m.full_name}
            </label>
          ))}
        </div>
      </fieldset>
    </Dialog>
  );
}

function SummaryCard({ fs }: { fs: FoodSession }) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["food", "summary", fs.id], queryFn: () => get<FoodSummary>(`food/sessions/${fs.id}/summary`) });
  const group = useMutation({
    mutationFn: ({ id, action }: { id: string; action: string }) => post(`food/groups/${id}/${action}`, {}),
    onSuccess: () => { toast("Updated"); void qc.invalidateQueries({ queryKey: ["food"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const GROUP_ACTIONS: Record<string, string[]> = {
    PENDING: ["submit"], SUBMITTED: ["confirm", "fail"], CONFIRMED: ["deliver", "fail"], INELIGIBLE: ["keep", "drop"],
  };
  return (
    <Card title="Summary (organizer)">
      <Query q={q}>
        {(sm) => (
          <>
            <div className="stats">
              <div className="stat"><div className="stat-value">{sm.participants_total}</div><div className="stat-label">Participants</div></div>
              <div className="stat"><div className="stat-value"><Money minor={sm.total_minor} currency={fs.currency} /></div><div className="stat-label">Total</div></div>
              <div className="stat"><div className="stat-value"><Money minor={sm.company_total_minor} currency={fs.currency} /></div><div className="stat-label">Company pays</div></div>
              <div className="stat"><div className="stat-value"><Money minor={sm.employee_total_minor} currency={fs.currency} /></div><div className="stat-label">Employees pay</div></div>
            </div>
            {sm.groups.map((g) => (
              <section key={g.vendor_id} className="subcard">
                <div className="row between">
                  <strong>{g.vendor_name} <Badge value={g.status} /></strong>
                  <span className="row">
                    {g.id ? (GROUP_ACTIONS[g.status] ?? []).map((a) => (
                      <Button key={a} busy={group.isPending} onClick={() => group.mutate({ id: g.id!, action: a })}>{a}</Button>
                    )) : null}
                  </span>
                </div>
                {g.ineligible_reasons.length ? <div className="notice warn small">{g.ineligible_reasons.join("; ")}</div> : null}
                <table>
                  <thead><tr><th>Item</th><th>Qty</th><th>Total</th></tr></thead>
                  <tbody>
                    {g.lines.map((l) => <tr key={l.menu_item_id}><td>{l.name}</td><td className="num">{l.quantity}</td><td><Money minor={l.total_minor} currency={fs.currency} /></td></tr>)}
                    <tr><td>Delivery</td><td /><td><Money minor={g.delivery_fee_minor} currency={fs.currency} /></td></tr>
                  </tbody>
                </table>
              </section>
            ))}
          </>
        )}
      </Query>
    </Card>
  );
}
