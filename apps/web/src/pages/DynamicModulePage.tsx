import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, errorMessage, get } from "../api/client";
import type { FrontendRouteManifest } from "../api/types";
import { manifestLabel } from "../app/manifestLabel";
import { useI18n } from "../i18n";
import { Badge, Button, Card, DataTable, Dialog, Empty, PageHeader, Query, TextArea, TextInput, useToast } from "../ui/ui";

type Row = Record<string, unknown>;
type FormField = NonNullable<FrontendRouteManifest["create_fields"]>[number];
type RowAction = NonNullable<FrontendRouteManifest["row_actions"]>[number];

const HIDDEN_COLUMNS = new Set(["id", "organization_id"]);

/** Blank optional fields are left out, so the server applies its own defaults. */
function toPayload(fields: FormField[], form: Record<string, string>): Row {
  const payload: Row = {};
  for (const f of fields) {
    const value = (form[f.name] ?? "").trim();
    if (value) payload[f.name] = f.type === "integer" ? Number(value) : value;
  }
  return payload;
}

/** Plugins may answer with a bare array or with the platform's page envelope. */
function toRows(data: Row[] | { items: Row[] }): Row[] {
  return Array.isArray(data) ? data : data.items;
}

/**
 * A page rendered only from a module's manifest: list, create form and row actions.
 * The server already left out everything this person may not use.
 */
export function DynamicModulePage({ moduleId, route }: { moduleId: string; route: FrontendRouteManifest }) {
  const { t, locale } = useI18n();
  const title = manifestLabel(route, locale);
  if (!route.api_list_path) {
    return <><PageHeader title={title} /><Card><Empty>{t("plugin.noPage")}</Empty></Card></>;
  }
  return <ModuleTable moduleId={moduleId} route={route} listPath={route.api_list_path} title={title} />;
}

function ModuleTable({ moduleId, route, listPath, title }: {
  moduleId: string; route: FrontendRouteManifest; listPath: string; title: string;
}) {
  const { t, locale } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [creating, setCreating] = useState(false);
  const queryKey = ["plugin", moduleId, listPath];
  const actions = route.row_actions ?? [];

  const q = useQuery({ queryKey, queryFn: () => get<Row[] | { items: Row[] }>(listPath).then(toRows) });

  const runAction = useMutation({
    mutationFn: ({ row, action }: { row: Row; action: RowAction }) =>
      api(action.method ?? "POST", action.path_template.replaceAll("{id}", encodeURIComponent(String(row.id)))),
    onSuccess: () => toast(t("plugin.actionDone")),
    onError: (e) => toast(errorMessage(e), "bad"),
    // After an error too: the row may have changed under the person.
    onSettled: () => qc.invalidateQueries({ queryKey: ["plugin", moduleId] }),
  });
  const pressed = runAction.isPending ? runAction.variables : null;

  const columnsFor = (rows: Row[]) => {
    const declared = route.columns ?? [];
    if (declared.length) return declared;
    return Object.keys(rows[0] ?? {}).filter((k) => !HIDDEN_COLUMNS.has(k)).slice(0, 6);
  };
  const actionsFor = (row: Row) => actions.filter((a) => !a.when_status || a.when_status === row.status);

  return (
    <>
      <PageHeader
        title={title}
        actions={route.api_create_path
          ? <Button variant="primary" onClick={() => setCreating(true)}>{t("plugin.newItem")}</Button>
          : undefined}
      />
      <Card>
        <Query q={q}>
          {(rows) => (
            <DataTable
              caption={title}
              rows={rows}
              rowKey={(r) => String(r.id ?? JSON.stringify(r))}
              empty={t("plugin.empty")}
              columns={[
                ...columnsFor(rows).map((k) => ({
                  header: k.replaceAll("_", " "),
                  cell: (r: Row) => k === "status" && typeof r[k] === "string"
                    ? <Badge value={r[k]} />
                    : String(r[k] ?? "—"),
                })),
                ...(actions.length
                  ? [{
                    header: t("common.actions"),
                    cell: (r: Row) => (
                      <span className="row">
                        {actionsFor(r).map((a) => (
                          <Button
                            key={a.path_template}
                            variant="ghost"
                            disabled={runAction.isPending}
                            busy={pressed?.row.id === r.id && pressed?.action === a}
                            onClick={() => runAction.mutate({ row: r, action: a })}
                          >
                            {manifestLabel(a, locale)}
                          </Button>
                        ))}
                      </span>
                    ),
                  }]
                  : []),
              ]}
            />
          )}
        </Query>
      </Card>
      {creating && route.api_create_path ? (
        <CreateDialog
          path={route.api_create_path}
          fields={route.create_fields ?? []}
          onClose={() => setCreating(false)}
          onCreated={() => {
            setCreating(false);
            toast(t("plugin.created"));
            void qc.invalidateQueries({ queryKey: ["plugin", moduleId] });
          }}
        />
      ) : null}
    </>
  );
}

function CreateDialog({ path, fields, onClose, onCreated }: {
  path: string; fields: FormField[]; onClose: () => void; onCreated: () => void;
}) {
  const { t, locale } = useI18n();
  const toast = useToast();
  const [form, setForm] = useState<Record<string, string>>({});
  const create = useMutation({
    mutationFn: () => api("POST", path, { body: toPayload(fields, form) }),
    onSuccess: onCreated,
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const valid = fields.every((f) => !f.required || !!(form[f.name] ?? "").trim());

  return (
    <Dialog
      open
      title={t("plugin.newItem")}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>{t("common.cancel")}</Button>
          <Button variant="primary" disabled={!valid} busy={create.isPending} onClick={() => create.mutate()}>
            {t("common.save")}
          </Button>
        </>
      }
    >
      <div className="stack">
        {fields.map((f) => {
          const shared = {
            label: manifestLabel(f, locale),
            required: !!f.required,
            maxLength: f.max_length ?? undefined,
            value: form[f.name] ?? "",
          };
          const set = (value: string) => setForm((prev) => ({ ...prev, [f.name]: value }));
          if (f.type === "multiline") return <TextArea key={f.name} {...shared} onChange={(e) => set(e.target.value)} />;
          const type = f.type === "integer" ? "number" : f.type === "date" ? "date" : "text";
          return <TextInput key={f.name} {...shared} type={type} onChange={(e) => set(e.target.value)} />;
        })}
      </div>
    </Dialog>
  );
}
