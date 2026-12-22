import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { downloadFile, errorMessage, get, patch, post } from "../../api/client";
import type { MenuItem, Vendor } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { enumLabel, useI18n } from "../../i18n";
import { CsvImport } from "../../ui/CsvImport";
import { Money } from "../../ui/format";
import { Badge, Button, Card, DataTable, Dialog, Forbidden, PageHeader, Query, SelectInput, TextArea, TextInput, useToast } from "../../ui/ui";
import { parseAmount, parseNonNegative, toInput } from "../finance/amount";

const KINDS = ["RESTAURANT", "CAFETERIA", "CORPORATE_CANTEEN", "INTERNAL_KITCHEN", "CATERING", "OTHER"];
const list = (text: string) => text.split(",").map((x) => x.trim()).filter(Boolean);

export function FoodVendors() {
  const s = useSession();
  return s.can("food.manage_vendors") ? <VendorAdmin /> : <Forbidden />;
}

function useSave(onDone?: () => void) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: (run: () => Promise<unknown>) => run(),
    onSuccess: () => {
      toast(t("common.saved"));
      void qc.invalidateQueries({ queryKey: ["food"] });
      onDone?.();
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
}

function VendorAdmin() {
  const { t, locale } = useI18n();
  const [editing, setEditing] = useState<Vendor | "new" | null>(null);
  const [menuOf, setMenuOf] = useState<string | null>(null);
  const q = useQuery({ queryKey: ["food", "vendors", "all"], queryFn: () => get<Vendor[]>("food/vendors", { include_inactive: true }) });
  const save = useSave();
  const selected = q.data?.find((v) => v.id === menuOf);
  return (
    <>
      <PageHeader title={t("food.vendorsMenus")} actions={<Button variant="primary" onClick={() => setEditing("new")}>{t("food.addVendor")}</Button>} />
      <Card title={t("food.vendors")}>
        <Query q={q} empty={(d) => d.length === 0}>
          {(rows) => (
            <DataTable caption={t("food.vendors")} rows={rows} rowKey={(v) => v.id} columns={[
              { header: t("food.name"), cell: (v) => v.name },
              { header: t("food.vendorKind"), cell: (v) => `${enumLabel(v.kind, locale)} · ${enumLabel(v.integration, locale)}` },
              { header: t("food.minOrder"), numeric: true, cell: (v) => <Money minor={v.min_order_minor} currency={v.currency} /> },
              { header: t("food.deliveryFee"), numeric: true, cell: (v) => <Money minor={v.delivery_fee_minor} currency={v.currency} /> },
              { header: t("common.status"), cell: (v) => <Badge value={v.status} /> },
              { header: t("common.actions"), cell: (v) => (
                <span className="row">
                  <Button aria-expanded={menuOf === v.id} onClick={() => setMenuOf(menuOf === v.id ? null : v.id)}>{t("food.menu")}</Button>
                  <Button variant="ghost" onClick={() => setEditing(v)}>{t("common.edit")}</Button>
                  <Button variant="ghost" onClick={() => save.mutate(() => patch(`food/vendors/${v.id}`, { status: v.status === "ACTIVE" ? "INACTIVE" : "ACTIVE" }))}>
                    {t(v.status === "ACTIVE" ? "food.deactivate" : "food.activate")}
                  </Button>
                </span>
              ) },
            ]} />
          )}
        </Query>
      </Card>
      {selected ? <Menu vendor={selected} /> : null}
      {editing ? <VendorDialog vendor={editing === "new" ? null : editing} onClose={() => setEditing(null)} /> : null}
    </>
  );
}

function VendorDialog({ vendor, onClose }: { vendor: Vendor | null; onClose: () => void }) {
  const { t, locale } = useI18n();
  const org = useOrgFormat();
  const currency = vendor?.currency ?? org.currency;
  const [f, setF] = useState({
    name: vendor?.name ?? "", kind: vendor?.kind ?? "RESTAURANT", integration: vendor?.integration ?? "MANUAL",
    min: toInput(vendor?.min_order_minor ?? 0, currency), fee: toInput(vendor?.delivery_fee_minor ?? 0, currency),
  });
  const min = parseNonNegative(f.min, currency);
  const fee = parseNonNegative(f.fee, currency);
  const save = useSave(onClose);
  const submit = () => save.mutate(() => {
    const common = { name: f.name.trim(), min_order_minor: min, delivery_fee_minor: fee };
    return vendor
      ? patch(`food/vendors/${vendor.id}`, common)
      : post("food/vendors", { ...common, kind: f.kind, integration: f.integration, currency });
  });
  return (
    <Dialog open title={vendor ? t("food.editVendor") : t("food.addVendor")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!f.name.trim() || min === null || fee === null} busy={save.isPending} onClick={submit}>{t("common.save")}</Button>
      </>
    }>
      <TextInput label={t("food.name")} required value={f.name} maxLength={200} onChange={(e) => setF({ ...f, name: e.target.value })} />
      {!vendor ? (
        <>
          <SelectInput label={t("food.vendorKind")} value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>
            {KINDS.map((k) => <option key={k} value={k}>{enumLabel(k, locale)}</option>)}
          </SelectInput>
          <SelectInput label={t("food.integration")} hint={t("food.integrationHint")} value={f.integration} onChange={(e) => setF({ ...f, integration: e.target.value })}>
            <option value="MANUAL">{enumLabel("MANUAL", locale)}</option>
            <option value="SIMULATED">{enumLabel("SIMULATED", locale)}</option>
          </SelectInput>
        </>
      ) : null}
      <TextInput label={`${t("food.minOrder")} (${currency})`} inputMode="decimal" value={f.min}
        onChange={(e) => setF({ ...f, min: e.target.value })} error={min === null ? t("food.priceInvalid") : null} />
      <TextInput label={`${t("food.deliveryFee")} (${currency})`} inputMode="decimal" value={f.fee}
        onChange={(e) => setF({ ...f, fee: e.target.value })} error={fee === null ? t("food.priceInvalid") : null} />
    </Dialog>
  );
}

function Menu({ vendor }: { vendor: Vendor }) {
  const { t } = useI18n();
  const [editing, setEditing] = useState<MenuItem | "new" | null>(null);
  const [importing, setImporting] = useState(false);
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({
    queryKey: ["food", "menu", vendor.id, "all"],
    queryFn: () => get<MenuItem[]>(`food/vendors/${vendor.id}/menu`, { include_unavailable: true }),
  });
  const save = useSave();
  return (
    <Card title={t("food.menuOf", { name: vendor.name })} actions={
      <>
        <Button onClick={() => void downloadFile(`food/vendors/${vendor.id}/menu.csv`, "menu.csv").catch((e) => toast(errorMessage(e), "bad"))}>{t("common.exportCsv")}</Button>
        <Button onClick={() => setImporting(true)}>{t("common.importCsv")}</Button>
        <Button variant="primary" onClick={() => setEditing("new")}>{t("food.addMenuItem")}</Button>
      </>
    }>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <DataTable caption={t("food.menuOf", { name: vendor.name })} rows={rows} rowKey={(m) => m.id} columns={[
            { header: t("food.item"), cell: (m) => m.name },
            { header: t("food.category"), cell: (m) => m.category },
            { header: t("food.price"), numeric: true, cell: (m) => <Money minor={m.price_minor} currency={vendor.currency} /> },
            { header: t("food.allergens"), cell: (m) => m.allergens?.join(", ") || "—" },
            { header: t("food.availability"), cell: (m) => t(m.available ? "food.available" : "food.notAvailable") },
            { header: t("common.actions"), cell: (m) => (
              <span className="row">
                <Button variant="ghost" onClick={() => setEditing(m)}>{t("common.edit")}</Button>
                <Button variant="ghost" onClick={() => save.mutate(() => patch(`food/menu-items/${m.id}`, { available: !m.available }))}>
                  {t(m.available ? "food.markUnavailable" : "food.markAvailable")}
                </Button>
              </span>
            ) },
          ]} />
        )}
      </Query>
      {importing ? (
        <CsvImport title={t("food.importMenu")} path={`food/vendors/${vendor.id}/menu/import`} columns={["name", "price"]}
          optional={["category", "description", "allergens", "dietary_labels", "available"]} note={t("food.importNote", { currency: vendor.currency })}
          onClose={() => setImporting(false)} onDone={(r) => {
            toast(t("csv.done", { created: r.created, updated: r.updated ?? 0 }));
            void qc.invalidateQueries({ queryKey: ["food"] });
          }} />
      ) : null}
      {editing ? <ItemDialog vendor={vendor} item={editing === "new" ? null : editing} onClose={() => setEditing(null)} /> : null}
    </Card>
  );
}

function ItemDialog({ vendor, item, onClose }: { vendor: Vendor; item: MenuItem | null; onClose: () => void }) {
  const { t } = useI18n();
  const [f, setF] = useState({
    name: item?.name ?? "", category: item?.category ?? "", description: item?.description ?? "",
    price: item ? toInput(item.price_minor, vendor.currency) : "", allergens: (item?.allergens ?? []).join(", "), dietary: (item?.dietary_labels ?? []).join(", "),
  });
  const price = parseAmount(f.price, vendor.currency);
  const save = useSave(onClose);
  const submit = () => save.mutate(() => {
    const body = {
      name: f.name.trim(), category: f.category.trim(), description: f.description, price_minor: price,
      allergens: list(f.allergens), dietary_labels: list(f.dietary),
    };
    return item ? patch(`food/menu-items/${item.id}`, body) : post(`food/vendors/${vendor.id}/menu`, body);
  });
  return (
    <Dialog open title={item ? t("food.editMenuItem") : t("food.addMenuItem")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!f.name.trim() || price === null} busy={save.isPending} onClick={submit}>{t("common.save")}</Button>
      </>
    }>
      <TextInput label={t("food.name")} required value={f.name} maxLength={200} onChange={(e) => setF({ ...f, name: e.target.value })} />
      <TextInput label={t("food.category")} value={f.category} maxLength={100} onChange={(e) => setF({ ...f, category: e.target.value })} />
      <TextArea label={t("food.description")} value={f.description} maxLength={2000} onChange={(e) => setF({ ...f, description: e.target.value })} />
      <TextInput label={`${t("food.price")} (${vendor.currency})`} required inputMode="decimal" value={f.price}
        onChange={(e) => setF({ ...f, price: e.target.value })} error={f.price && price === null ? t("food.priceInvalid") : null} />
      <TextInput label={t("food.allergens")} hint={t("food.commaSeparated")} value={f.allergens} onChange={(e) => setF({ ...f, allergens: e.target.value })} />
      <TextInput label={t("food.dietary")} hint={t("food.commaSeparated")} value={f.dietary} onChange={(e) => setF({ ...f, dietary: e.target.value })} />
    </Dialog>
  );
}
