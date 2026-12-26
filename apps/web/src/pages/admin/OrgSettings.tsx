import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, patch } from "../../api/client";
import type { Organization } from "../../api/types";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { Button, Card, SelectInput, TextInput, useToast } from "../../ui/ui";

export function OrgSettings() {
  const { t } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const org = s.organization!;
  const [f, setF] = useState({ name: org.name, timezone: org.timezone, currency: org.currency, locale: org.locale });
  const save = useMutation({
    mutationFn: () => patch<Organization>("organizations/current", f),
    onSuccess: () => {
      toast(t("common.saved"));
      void qc.invalidateQueries({ queryKey: ["org"] });
      void qc.invalidateQueries({ queryKey: ["me"] }); // the organization switcher shows the name
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const zones = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [org.timezone];
  return (
    <Card className="admin-settings" title={t("admin.org")}>
      <form className="admin-settings-grid" onSubmit={(e) => { e.preventDefault(); if (!save.isPending) save.mutate(); }}>
        <TextInput label={t("org.name")} required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
        <SelectInput label={t("org.timezone")} value={f.timezone} onChange={(e) => setF({ ...f, timezone: e.target.value })}>
          {(zones.includes(f.timezone) ? zones : [f.timezone, ...zones]).map((z) => <option key={z} value={z}>{z}</option>)}
        </SelectInput>
        <TextInput label={t("admin.currencyIso")} value={f.currency} maxLength={3} pattern="[A-Z]{3}" onChange={(e) => setF({ ...f, currency: e.target.value.toUpperCase() })} />
        <SelectInput label={t("admin.locale")} value={f.locale} onChange={(e) => setF({ ...f, locale: e.target.value })}>
          <option value="en" lang="en">English</option><option value="uk" lang="uk">Українська</option>
        </SelectInput>
        <div className="admin-settings-footer"><p className="muted small">{t("admin.slugIs", { slug: org.slug })}</p><Button type="submit" variant="primary" busy={save.isPending}>{t("common.save")}</Button></div>
      </form>
    </Card>
  );
}
