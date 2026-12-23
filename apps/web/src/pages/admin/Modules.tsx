import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post } from "../../api/client";
import type { Module } from "../../api/types";
import { enumLabel, useI18n } from "../../i18n";
import { Badge, Button, Card, ConfirmDialog, Query, useToast } from "../../ui/ui";
import { moduleName } from "./moduleName";

type State = "ENABLED" | "DISABLED" | "ARCHIVED" | "UNINSTALLED";

export function Modules() {
  const { t, locale } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [asking, setAsking] = useState<{ m: Module; state: State } | null>(null);
  const q = useQuery({ queryKey: ["modules", "admin"], queryFn: () => get<Module[]>("modules") });
  const move = useMutation({
    mutationFn: ({ m, state }: { m: Module; state: State }) =>
      post<Module>(`modules/${m.id}/lifecycle`, { lifecycle_state: state, confirm: state === "UNINSTALLED" }),
    onSuccess: (m) => {
      toast(t("admin.moduleState", { name: moduleName(m.id, locale), state: enumLabel(m.lifecycle_state, locale) }));
      void qc.invalidateQueries({ queryKey: ["modules"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
    onSettled: () => setAsking(null),
  });
  const message = asking
    ? t(asking.state === "UNINSTALLED" ? "admin.uninstallConfirm" : asking.state === "ARCHIVED" ? "admin.archiveConfirm" : "admin.disableConfirm",
        { name: moduleName(asking.m.id, locale) })
    : "";
  const label = asking?.state === "UNINSTALLED" ? t("admin.uninstall") : asking?.state === "ARCHIVED" ? t("admin.archive") : t("admin.disable");
  return (
    <Card className="admin-modules-card" title={t("admin.modules")}>
      <Query q={q}>
        {(rows) => (
          <ul className="list admin-module-grid">
            {rows.map((m) => (
              <li key={m.id} className="admin-module-panel">
                <div className="admin-module-description">
                  <div className="admin-module-heading"><strong>{moduleName(m.id, locale)}</strong><Badge value={m.lifecycle_state} /></div>
                  <span className="muted small">{t("admin.version", { version: m.version })}
                    {m.depends_on.length ? ` · ${t("admin.needs", { modules: m.depends_on.map((d) => moduleName(d, locale)).join(", ") })}` : ""}
                  </span>
                  <p className="small muted" lang="en">{m.description}</p>
                </div>
                <div className="row admin-module-actions">
                  <label className="check">
                    <input type="checkbox" role="switch" aria-label={t("admin.moduleSwitch", { name: moduleName(m.id, locale) })}
                      checked={m.enabled} disabled={move.isPending}
                      onChange={() => (m.enabled ? setAsking({ m, state: "DISABLED" }) : move.mutate({ m, state: "ENABLED" }))} />
                    {m.enabled ? t("admin.on") : t("admin.off")}
                  </label>
                  {m.lifecycle_state !== "ARCHIVED" && m.lifecycle_state !== "UNINSTALLED"
                    ? <Button onClick={() => setAsking({ m, state: "ARCHIVED" })}>{t("admin.archive")}</Button> : null}
                  {m.lifecycle_state !== "UNINSTALLED"
                    ? <Button variant="ghost" onClick={() => setAsking({ m, state: "UNINSTALLED" })}>{t("admin.uninstall")}</Button> : null}
                </div>
              </li>
            ))}
          </ul>
        )}
      </Query>
      <ConfirmDialog open={!!asking} message={message} confirmLabel={label} busy={move.isPending}
        onConfirm={() => asking && move.mutate(asking)} onClose={() => setAsking(null)} />
    </Card>
  );
}
