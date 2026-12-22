import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post } from "../api/client";
import type { FrontendRouteManifest } from "../api/types";
import { useI18n } from "../i18n";
import { Badge, Button, Card, DataTable, Dialog, PageHeader, Query, TextInput, useToast } from "../ui/ui";

/**
 * Generic manifest-driven page for third-party / extra modules registered via
 * OFFICEFLOW_EXTRA_MODULES (e.g., inventory, visitor_log). Works with zero edits
 * to apps/web core when a developer installs a new module.
 */
export function DynamicModulePage({ moduleId, route }: { moduleId: string; route: FrontendRouteManifest }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const apiPath = (route.api_prefix ?? `${moduleId}/items`).replace(/^\/+/, "");
  const fields = route.fields ?? [{ name: "name", label: "Name", required: true }];
  const actions = route.actions ?? [];
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState<Record<string, string>>({});
  const closeCreate = () => { setCreating(false); setForm({}); };

  const q = useQuery({
    queryKey: ["plugin", moduleId, apiPath],
    queryFn: () => get<Record<string, unknown>[]>(apiPath),
  });

  const create = useMutation({
    mutationFn: () => {
      const payload: Record<string, unknown> = {};
      for (const f of fields) {
        const val = (form[f.name] ?? "").trim();
        if (val || f.required) payload[f.name] = val;
      }
      return post(apiPath, payload);
    },
    onSuccess: () => {
      toast(t("plugin.created"));
      setForm({});
      setCreating(false);
      void qc.invalidateQueries({ queryKey: ["plugin", moduleId] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const runAction = useMutation({
    mutationFn: ({ id, action }: { id: string; action: string }) => post(`${apiPath}/${id}/${action}`),
    onSuccess: () => {
      toast(t("plugin.actionDone"));
      void qc.invalidateQueries({ queryKey: ["plugin", moduleId] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const valid = fields.every((f) => !f.required || !!(form[f.name] ?? "").trim());

  return (
    <>
      <PageHeader
        title={route.label || moduleId}
        actions={<Button variant="primary" onClick={() => setCreating(true)}>{t("plugin.newItem")}</Button>}
      />
      <Card>
        <Query q={q}>
          {(rows) => {
            const first = rows[0] ?? {};
            const keys = Object.keys(first).filter((k) => !["id", "organization_id"].includes(k)).slice(0, 6);
            return (
              <DataTable
                caption={route.label || moduleId}
                rows={rows}
                rowKey={(r) => String(r.id ?? JSON.stringify(r))}
                empty={t("plugin.empty")}
                columns={[
                  ...keys.map((k) => ({
                    header: k.replaceAll("_", " "),
                    cell: (r: Record<string, unknown>) =>
                      k === "status" && typeof r[k] === "string" ? <Badge value={r[k]} /> : String(r[k] ?? "—"),
                  })),
                  ...(actions.length
                    ? [{
                      header: t("common.actions"),
                      cell: (r: Record<string, unknown>) => (
                        <span className="row">
                          {actions.map((a) => (
                            <Button
                              key={a.name}
                              variant="ghost"
                              busy={runAction.isPending}
                              onClick={() => runAction.mutate({ id: String(r.id), action: a.name })}
                            >
                              {a.label}
                            </Button>
                          ))}
                        </span>
                      ),
                    }]
                    : []),
                ]}
              />
            );
          }}
        </Query>
      </Card>
      <Dialog
        open={creating}
        title={t("plugin.newItem")}
        onClose={closeCreate}
        footer={
          <>
            <Button onClick={closeCreate}>{t("common.cancel")}</Button>
            <Button variant="primary" disabled={!valid} busy={create.isPending} onClick={() => create.mutate()}>
              {t("common.save")}
            </Button>
          </>
        }
      >
        <div className="stack">
          {fields.map((f) => (
            <TextInput
              key={f.name}
              label={f.label}
              required={!!f.required}
              value={form[f.name] ?? ""}
              onChange={(e) => setForm((prev) => ({ ...prev, [f.name]: e.target.value }))}
            />
          ))}
        </div>
      </Dialog>
    </>
  );
}
