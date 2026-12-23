import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, patch, post, put } from "../../api/client";
import type { Department, Member, Page } from "../../api/types";
import { useSession } from "../../app/session";
import { roleLabel, useI18n } from "../../i18n";
import { Badge, Button, Card, ConfirmDialog, DataTable, Dialog, Pagination, Query, SelectInput, TextInput, useToast } from "../../ui/ui";
import { RoleFields, scopeError } from "./roleFields";

const LIMIT = 25;

export function Members() {
  const { t, locale } = useI18n();
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [editing, setEditing] = useState<Member | null>(null);
  const depts = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments") });
  const q = useQuery({
    queryKey: ["members", query, offset],
    queryFn: () => get<Page<Member>>("organizations/current/members", { q: query || undefined, limit: LIMIT, offset }),
  });
  const dept = (id: string | null) => depts.data?.find((d) => d.id === id)?.name ?? "—";
  return (
    <Card className="admin-members-card" title={t("admin.members")} actions={q.data ? <span className="admin-visible-count num">{q.data.total}</span> : undefined}>
      <div className="admin-members-toolbar"><TextInput label={t("common.search")} type="search" value={query} onChange={(e) => { setQuery(e.target.value); setOffset(0); }} /></div>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <DataTable caption={t("admin.members")} rows={d.items} rowKey={(m) => m.membership_id} columns={[
              { header: t("admin.fullName"), cell: (m) => <div className="admin-member-name"><span className="admin-member-avatar" aria-hidden="true">{m.full_name.trim().split(/\s+/).slice(0, 2).map((word) => word.slice(0, 1)).join("")}</span><strong>{m.full_name}</strong></div> },
              { header: t("admin.email"), cell: (m) => <span className="admin-member-email">{m.email}</span> },
              { header: t("admin.department"), cell: (m) => <span className="admin-member-department">{dept(m.department_id)}</span> },
              { header: t("admin.rolesCol"), cell: (m) => <div className="admin-role-tags">{m.roles.map((r) => <span key={`${r.role}-${r.department_id ?? ""}`} className="admin-role-tag small">{roleLabel(r.role, locale)}{r.department_id ? ` (${dept(r.department_id)})` : ""}</span>)}</div> },
              { header: t("common.status"), cell: (m) => <Badge value={m.status} /> },
              { header: t("common.actions"), cell: (m) => <Button aria-label={t("admin.editNamed", { name: m.full_name })} onClick={() => setEditing(m)}>{t("common.edit")}</Button> },
            ]} />
            <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
      {editing ? <EditMember m={editing} departments={depts.data ?? []} onClose={() => setEditing(null)} /> : null}
    </Card>
  );
}

function EditMember({ m, departments, onClose }: { m: Member; departments: Department[]; onClose: () => void }) {
  const { t } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const [deptId, setDeptId] = useState(m.department_id ?? "");
  const [roles, setRoles] = useState(m.roles.map((r) => ({ role: r.role, department_id: r.department_id ?? "" })));
  const [confirming, setConfirming] = useState(false);
  const other = m.user_id !== s.me.user.id;
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["members"] });
    if (!other) void qc.invalidateQueries({ queryKey: ["access"] });
  };
  const done = (message: string) => { toast(message); refresh(); onClose(); };
  const fail = (e: unknown) => toast(errorMessage(e), "bad");
  const save = useMutation({
    mutationFn: async () => {
      if (deptId !== (m.department_id ?? "")) {
        await patch(`organizations/current/members/${m.membership_id}`, { department_id: deptId || null });
      }
      if (s.can("users.assign_roles")) {
        await put(`organizations/current/members/${m.membership_id}/roles`, {
          assignments: roles.map((r) => ({ role: r.role, department_id: r.department_id || null })),
        });
      }
    },
    onSuccess: () => done(t("admin.memberUpdated")),
    // The department may be saved although the roles were refused.
    onError: (e) => { fail(e); refresh(); },
  });
  const status = useMutation({
    mutationFn: (st: string) => patch(`organizations/current/members/${m.membership_id}`, { status: st }),
    onSuccess: () => done(t("admin.statusChanged")),
    onError: fail,
    onSettled: () => setConfirming(false),
  });
  const sessions = useMutation({
    mutationFn: () => post(`organizations/current/members/${m.membership_id}/revoke-sessions`),
    onSuccess: () => toast(t("admin.sessionsRevoked")),
    onError: fail,
  });
  return (
    <>
      <Dialog open={!confirming} title={m.full_name} onClose={onClose} footer={
        <>
          {other ? (
            m.status === "ACTIVE"
              ? <Button variant="danger" onClick={() => setConfirming(true)}>{t("admin.deactivate")}</Button>
              : <Button busy={status.isPending} onClick={() => status.mutate("ACTIVE")}>{t("admin.reactivate")}</Button>
          ) : null}
          {other && s.can("users.assign_roles") ? <Button busy={sessions.isPending} onClick={() => sessions.mutate()}>{t("admin.revokeSessions")}</Button> : null}
          <Button onClick={onClose}>{t("common.cancel")}</Button>
          <Button variant="primary" disabled={!roles.length || roles.some((r) => scopeError(r.role, r.department_id))} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button>
        </>
      }>
        <SelectInput label={t("admin.department")} value={deptId} onChange={(e) => setDeptId(e.target.value)}>
          <option value="">—</option>
          {departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
        </SelectInput>
        {s.can("users.assign_roles") ? (
          <fieldset>
            <legend>{t("admin.rolesCol")}</legend>
            {roles.map((r, i) => (
              <div key={i} className="row">
                <RoleFields role={r.role} departmentId={r.department_id} departments={departments}
                  onChange={(role, department_id) => setRoles(roles.map((x, j) => (j === i ? { role, department_id } : x)))} />
                <Button variant="ghost" aria-label={t("admin.removeRole")} onClick={() => setRoles(roles.filter((_, j) => j !== i))}>✕</Button>
              </div>
            ))}
            <Button variant="ghost" onClick={() => setRoles([...roles, { role: "employee", department_id: "" }])}>{t("admin.addRole")}</Button>
          </fieldset>
        ) : null}
      </Dialog>
      <ConfirmDialog open={confirming} title={t("admin.deactivateTitle", { name: m.full_name })} message={t("admin.deactivateConfirm")}
        confirmLabel={t("admin.deactivate")} busy={status.isPending}
        onConfirm={() => status.mutate("DEACTIVATED")} onClose={() => setConfirming(false)} />
    </>
  );
}
