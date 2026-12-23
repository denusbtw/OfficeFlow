import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { del, errorMessage, get, patch, post } from "../../api/client";
import type { Department } from "../../api/types";
import { useI18n } from "../../i18n";
import { Button, Card, ConfirmDialog, Dialog, Query, SelectInput, TextInput, useToast } from "../../ui/ui";

export function Departments() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState("");
  const [parent, setParent] = useState("");
  const [editing, setEditing] = useState<Department | null>(null);
  const [removing, setRemoving] = useState<Department | null>(null);
  const q = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments") });
  const done = (message: string) => { toast(message); void qc.invalidateQueries({ queryKey: ["departments"] }); };
  const fail = (e: unknown) => toast(errorMessage(e), "bad");
  const create = useMutation({
    mutationFn: () => post<Department>("departments", { name: name.trim(), parent_id: parent || null }),
    onSuccess: () => { done(t("admin.departmentAdded")); setName(""); },
    onError: fail,
  });
  const save = useMutation({
    mutationFn: (d: Department) => patch<Department>(`departments/${d.id}`, { name: d.name.trim(), parent_id: d.parent_id }),
    onSuccess: () => { done(t("admin.departmentSaved")); setEditing(null); },
    onError: fail,
  });
  const remove = useMutation({
    mutationFn: (id: string) => del(`departments/${id}`),
    onSuccess: () => done(t("admin.departmentDeleted")),
    onError: fail,
    onSettled: () => setRemoving(null),
  });
  const rows = q.data ?? [];
  return (
    <Card title={t("admin.departments")} className="admin-department-card">
      <form className="form-row admin-form-toolbar" onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }}>
        <TextInput label={t("admin.newDepartment")} value={name} onChange={(e) => setName(e.target.value)} />
        <SelectInput label={t("admin.parent")} value={parent} onChange={(e) => setParent(e.target.value)}>
          <option value="">—</option>
          {rows.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
        </SelectInput>
        <Button type="submit" variant="primary" disabled={!name.trim()} busy={create.isPending}>{t("common.add")}</Button>
      </form>
      <Query q={q} empty={(d) => d.length === 0}>
        {(list) => (
          <ul className="list admin-department-list">
            {list.map((d) => (
              <li key={d.id} className="row between">
                <span className="admin-department-name"><span className="admin-department-mark" aria-hidden="true">{d.name.slice(0,1)}</span><span>{d.name}
                  {d.parent_id ? <span className="muted small"> · {t("admin.inParent", { name: list.find((x) => x.id === d.parent_id)?.name ?? "—" })}</span> : null}
                </span></span>
                <span className="row">
                  <Button aria-label={t("admin.editNamed", { name: d.name })} onClick={() => setEditing(d)}>{t("common.edit")}</Button>
                  <Button variant="ghost" aria-label={t("admin.deleteNamed", { name: d.name })} onClick={() => setRemoving(d)}>{t("common.delete")}</Button>
                </span>
              </li>
            ))}
          </ul>
        )}
      </Query>
      {editing ? (
        <Dialog open title={t("admin.departmentEdit")} onClose={() => setEditing(null)} footer={
          <>
            <Button onClick={() => setEditing(null)}>{t("common.cancel")}</Button>
            <Button variant="primary" disabled={!editing.name.trim()} busy={save.isPending} onClick={() => save.mutate(editing)}>{t("common.save")}</Button>
          </>
        }>
          <TextInput label={t("admin.name")} value={editing.name} onChange={(e) => setEditing({ ...editing, name: e.target.value })} />
          <SelectInput label={t("admin.parent")} value={editing.parent_id ?? ""} onChange={(e) => setEditing({ ...editing, parent_id: e.target.value || null })}>
            <option value="">—</option>
            {rows.filter((d) => d.id !== editing.id).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </SelectInput>
        </Dialog>
      ) : null}
      <ConfirmDialog open={!!removing} message={t("admin.departmentDelete", { name: removing?.name ?? "" })}
        confirmLabel={t("common.delete")} busy={remove.isPending}
        onConfirm={() => removing && remove.mutate(removing.id)} onClose={() => setRemoving(null)} />
    </Card>
  );
}
