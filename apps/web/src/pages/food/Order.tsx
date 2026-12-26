import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type MouseEvent } from "react";
import { errorMessage, del, get, post, put } from "../../api/client";
import type { FoodSession, Member, MenuItem, MyOrder, Page, Vendor } from "../../api/types";
import { toggled } from "../../app/lists";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { Money } from "../../ui/format";
import { Button, Card, ConfirmButton, Dialog, ErrorState, Loading, SelectInput, TextInput, useToast } from "../../ui/ui";
import { useIdempotencyKey } from "../finance/amount";

/** Pure helper: cart quantities (+ optional dietary notes) to the PUT my-order body (zero lines dropped). */
export function cartToLines(cart: Record<string, number>, dietary: Record<string, string> = {}) {
  return Object.entries(cart)
    .filter(([, q]) => q > 0)
    .map(([menu_item_id, quantity]) => ({
      menu_item_id,
      quantity,
      ...(dietary[menu_item_id]?.trim() ? { dietary_note: dietary[menu_item_id].trim() } : {}),
    }));
}

function jumpToSection(event: MouseEvent<HTMLAnchorElement>, id: string) {
  const target = document.getElementById(id);
  if (!target) return;
  event.preventDefault();
  target.focus({ preventScroll: true });
  target.scrollIntoView?.({ block: "start" });
}

export function MyOrderEditor({ fs, editable, showSummary = false }: { fs: FoodSession; editable: boolean; showSummary?: boolean }) {
  const { t, locale } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const vendorIds = fs.vendor_ids ?? [];
  const menus = useQueries({
    queries: vendorIds.map((v) => ({ queryKey: ["food", "menu", v], queryFn: () => get<MenuItem[]>(`food/vendors/${v}/menu`) })),
  });
  const vendors = useQuery({ queryKey: ["food", "vendors"], queryFn: () => get<Vendor[]>("food/vendors") });
  const order = useQuery({ queryKey: ["food", "order", fs.id], queryFn: () => get<MyOrder>(`food/sessions/${fs.id}/my-order`) });
  const lines = order.data?.lines ?? [];
  const saved = Object.fromEntries(lines.map((l) => [l.menu_item_id, l.quantity]));
  const savedDietary = Object.fromEntries(lines.map((l) => [l.menu_item_id, l.dietary_note ?? ""]));
  // Unsaved edits on top of the saved order; null = nothing edited (derived, no effect needed).
  const [edits, setCart] = useState<Record<string, number> | null>(null);
  const [dietaryEdits, setDietary] = useState<Record<string, string> | null>(null);
  const cart = edits ?? saved;
  const dietary = dietaryEdits ?? savedDietary;
  const [sharing, setSharing] = useState<MenuItem | null>(null);
  const [exclude, setExclude] = useState("");
  const [search, setSearch] = useState("");
  const [menuVendor, setMenuVendor] = useState("");
  const menuLoading = menus.some((m) => m.isPending);
  const menuError = menus.find((m) => m.error);
  const items = menus.flatMap((m) => m.data ?? []).filter((i) => i.available);
  const allergens = [...new Set(items.flatMap((i) => i.allergens ?? []))].sort();
  const needle = search.trim().toLocaleLowerCase(locale);
  const shown = items.filter((i) => (!exclude || !(i.allergens ?? []).includes(exclude))
    && (!menuVendor || i.vendor_id === menuVendor)
    && (!needle || `${i.name} ${i.category} ${i.description ?? ""}`.toLocaleLowerCase(locale).includes(needle)));
  // A saved line whose item can no longer be ordered would make the server refuse the whole save.
  const gone = menuLoading || menuError ? [] : lines.filter((l) => !items.some((i) => i.id === l.menu_item_id));
  const orderable = Object.fromEntries(Object.entries(cart).filter(([id]) => !gone.some((g) => g.menu_item_id === id)));
  // Lines already saved keep the price they were added at.
  const price = (i: MenuItem) => lines.find((l) => l.menu_item_id === i.id)?.unit_price_minor ?? i.price_minor;
  const sharedTotal = order.data?.shared.reduce((a, x) => a + x.my_share_minor, 0) ?? 0;
  // After ordering closes the server's lines are the order, whatever happened to the menu since.
  const total = sharedTotal + (editable
    ? items.reduce((sum, i) => sum + (cart[i.id] ?? 0) * price(i), 0)
    : lines.reduce((sum, l) => sum + l.total_minor, 0));
  const dirty = gone.length > 0 || JSON.stringify(cartToLines(cart, dietary)) !== JSON.stringify(cartToLines(saved, savedDietary));
  const save = useMutation({
    mutationFn: () => put<MyOrder>(`food/sessions/${fs.id}/my-order`, { lines: cartToLines(orderable, dietary) }),
    onSuccess: (o) => {
      qc.setQueryData(["food", "order", fs.id], o);
      void qc.invalidateQueries({ queryKey: ["food", "summary", fs.id] });
      setCart(null);
      setDietary(null);
      toast(t("food.orderSaved"));
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const unshare = useMutation({
    mutationFn: (id: string) => del(`food/shared-items/${id}`),
    onSuccess: () => {
      toast(t("food.sharedRemoved"));
      void qc.invalidateQueries({ queryKey: ["food", "order", fs.id] });
      void qc.invalidateQueries({ queryKey: ["food", "summary", fs.id] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const vendorName = (id: string) => vendors.data?.find((v) => v.id === id)?.name ?? "";
  if (order.error) return <ErrorState error={order.error} onRetry={() => order.refetch()} />;
  return (
    <div className="food-order-grid">
      <Card className="food-menu-card" title={t("food.menu")}>
        {menuLoading ? <Loading /> : null}
        {menuError ? <ErrorState error={menuError.error} onRetry={() => menuError.refetch()} /> : null}
        <div className="food-menu-tools">
        <TextInput type="search" label={t("common.search")} value={search} onChange={(e) => setSearch(e.target.value)} />
        {vendorIds.length > 1 ? (
          <SelectInput label={t("food.vendors")} value={menuVendor} onChange={(e) => setMenuVendor(e.target.value)}>
            <option value="">{t("common.all")}</option>
            {vendorIds.map((id) => <option key={id} value={id}>{vendorName(id) || id}</option>)}
          </SelectInput>
        ) : null}
        {allergens.length ? (
          <SelectInput label={t("food.allergenFilter")} value={exclude} onChange={(e) => setExclude(e.target.value)}>
            <option value="">{t("common.none")}</option>
            {allergens.map((a) => <option key={a} value={a}>{a}</option>)}
          </SelectInput>
        ) : null}
        </div>
        <nav className="food-menu-shortcuts" aria-label={t("food.orders")}>
          <a className="btn btn-secondary" href="#food-order-cart" onClick={(event) => jumpToSection(event, "food-order-cart")}>{t("food.myOrder")} <span aria-hidden="true">↓</span></a>
          {showSummary ? <a className="btn btn-secondary" href="#food-order-summary" onClick={(event) => jumpToSection(event, "food-order-summary")}>{t("food.summary")} <span aria-hidden="true">↓</span></a> : null}
        </nav>
        {shown.length === 0 && !menuLoading && !menuError ? <p className="muted">{t("state.empty")}</p> : null}
        <ul className="food-menu-grid">
          {shown.map((i) => (
            <li key={i.id} className="food-menu-item" data-selected={(cart[i.id] ?? 0) > 0}>
              <div className="food-menu-top">
                <div><strong>{i.name}</strong><div className="small muted">{vendorName(i.vendor_id)} · {i.category}</div></div>
                <span className="food-menu-price"><Money minor={price(i)} currency={fs.currency} /></span>
              </div>
              {i.dietary_labels.length ? <div className="food-dietary-tags">{i.dietary_labels.map((d) => <span key={d} className="badge badge-info">{d}</span>)}</div> : null}
              {i.description ? <p className="small muted">{i.description}</p> : null}
              <span className="food-allergens small">{t("food.allergens")}: {i.allergens?.length ? i.allergens.join(", ") : t("food.noAllergensListed")}</span>
              {editable ? (
                <div className="food-menu-controls">
                  <label className="sr-only" htmlFor={`q-${i.id}`}>{t("food.quantityOf", { name: i.name })}</label>
                  <input id={`q-${i.id}`} className="qty" type="number" min={0} max={50} disabled={order.isPending} value={cart[i.id] ?? 0}
                    onChange={(e) => setCart({ ...cart, [i.id]: Math.max(0, Math.min(50, Math.trunc(Number(e.target.value)) || 0)) })} />
                  <Button variant="ghost" aria-label={t("food.shareName", { name: i.name })} onClick={() => setSharing(i)}>{t("food.share")}</Button>
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      </Card>
      <div id="food-order-cart" tabIndex={-1} className="food-cart-anchor food-jump-target" role="region" aria-label={t("food.myOrder")}>
      <Card className="food-cart" title={t("food.myOrder")}>
        {order.isPending ? <Loading /> : (
          <>
            {editable && gone.length ? (
              <div className="notice warn" role="alert">
                {t("food.unavailableRemoved", { names: gone.map((g) => g.name).join(", ") })}
              </div>
            ) : null}
            {(editable ? !Object.values(orderable).some((q) => q > 0) : lines.length === 0) && !order.data?.shared.length ? <p className="food-cart-empty">{t(editable ? "food.cartEmpty" : "state.empty")}</p> : null}
            <ul className="list food-cart-lines">
              {editable ? null : lines.map((l) => (
                <li key={l.menu_item_id} className="stack">
                  <div className="row between"><span>{l.quantity} × {l.name}</span><Money minor={l.total_minor} currency={fs.currency} /></div>
                  {l.dietary_note ? <span className="small muted">{l.dietary_note}</span> : null}
                </li>
              ))}
              {(editable ? items : []).filter((i) => (cart[i.id] ?? 0) > 0).map((i) => (
                <li key={i.id} className="stack">
                  <div className="row between"><span>{cart[i.id]} × {i.name}</span><Money minor={cart[i.id] * price(i)} currency={fs.currency} /></div>
                  <TextInput label={t("food.dietaryNote")} maxLength={300} value={dietary[i.id] ?? ""}
                    onChange={(e) => setDietary({ ...dietary, [i.id]: e.target.value })} />
                </li>
              ))}
              {order.data?.shared.map((sh) => (
                <li key={sh.shared_item_id} className="row between">
                  <span>{t("food.sharedLine", { quantity: sh.quantity, name: sh.name, weight: sh.weight })}</span>
                  <span className="row">
                    <Money minor={sh.my_share_minor} currency={fs.currency} />
                    {editable ? <ConfirmButton message={t("food.removeSharedConfirm", { name: sh.name })} onConfirm={() => unshare.mutate(sh.shared_item_id)}>{t("food.remove")}</ConfirmButton> : null}
                  </span>
                </li>
              ))}
            </ul>
            <p className="row between food-cart-total" aria-live="polite"><strong>{t("food.items")}</strong><strong><Money minor={total} currency={fs.currency} /></strong></p>
            <p className="muted small">{t("food.splitLater")}</p>
            {editable ? <Button variant="primary" disabled={!dirty || menuLoading || !!menuError} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button> : null}
          </>
        )}
      </Card>
      </div>
      {sharing ? <ShareDialog fs={fs} item={sharing} onClose={() => setSharing(null)} /> : null}
    </div>
  );
}

function ShareDialog({ fs, item, onClose }: { fs: FoodSession; item: MenuItem; onClose: () => void }) {
  const { t } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const [who, setWho] = useState<string[]>([s.me.user.id]);
  const [qty, setQty] = useState(1);
  const keyFor = useIdempotencyKey("share");
  const members = useQuery({ queryKey: ["members", "all"], queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }) });
  const share = useMutation({
    mutationFn: () => {
      const body = { menu_item_id: item.id, quantity: qty, shares: who.map((user_id) => ({ user_id, weight: 1 })) };
      return post<MyOrder>(`food/sessions/${fs.id}/shared-items`, body, { headers: { "Idempotency-Key": keyFor(body) } });
    },
    onSuccess: (o) => {
      qc.setQueryData(["food", "order", fs.id], o);
      void qc.invalidateQueries({ queryKey: ["food", "summary", fs.id] });
      toast(t("food.sharedAdded"));
      onClose();
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Dialog open title={t("food.shareName", { name: item.name })} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={who.length < 2} busy={share.isPending} onClick={() => share.mutate()}>{t("food.share")}</Button>
      </>
    }>
      <TextInput label={t("food.quantity")} type="number" min={1} max={50} value={qty}
        onChange={(e) => setQty(Math.max(1, Math.min(50, Math.trunc(Number(e.target.value)) || 1)))} />
      <fieldset>
        <legend>{t("food.splitWith")}</legend>
        {members.isPending ? <Loading /> : null}
        {members.error ? <ErrorState error={members.error} onRetry={() => members.refetch()} /> : null}
        <div className="scroll">
          {(members.data?.items ?? []).filter((m) => m.status === "ACTIVE").map((m) => (
            <label key={m.user_id} className="check">
              <input type="checkbox" checked={who.includes(m.user_id)} disabled={m.user_id === s.me.user.id}
                onChange={() => setWho(toggled(who, m.user_id))} />
              {m.full_name}
            </label>
          ))}
        </div>
      </fieldset>
    </Dialog>
  );
}
