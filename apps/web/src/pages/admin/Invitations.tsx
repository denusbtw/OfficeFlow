import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post } from "../../api/client";
import type { Department, Invitation, Role } from "../../api/types";
import { useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Badge, Button, Card, ConfirmDialog, DataTable, Query, SelectInput, TextInput, useToast } from "../../ui/ui";
import { RoleFields, scopeError } from "./roleFields";

export function Invitations() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const depts = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments") });
  const list = useQuery({ queryKey: ["invitations"], queryFn: () => get<Invitation[]>("organizations/current/invitations") });
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("employee");
  const [scope, setScope] = useState("");
  const [dept, setDept] = useState("");
  const [last, setLast] = useState<Invitation | null>(null);
  const [revoking, setRevoking] = useState<Invitation | null>(null);
  const refresh = () => void qc.invalidateQueries({ queryKey: ["invitations"] });
  const invite = useMutation({
    mutationFn: () => post<Invitation>("organizations/current/invitations", {
      email: email.trim(), roles: [{ role, department_id: scope || null }], department_id: dept || null,
    }),
    onSuccess: (inv) => { setLast(inv); setEmail(""); toast(t("admin.inviteCreated")); refresh(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const revoke = useMutation({
    mutationFn: (id: string) => post(`organizations/current/invitations/${id}/revoke`),
    onSuccess: () => { toast(t("admin.inviteRevoked")); setLast(null); refresh(); },
    onError: (e) => toast(errorMessage(e), "bad"),
    onSettled: () => setRevoking(null),
  });
  const valid = email.includes("@") && !scopeError(role, scope);
  return (
    <Card className="admin-invitations-card" title={t("admin.invitations")}>
      <form className="form-row admin-form-toolbar" onSubmit={(e) => { e.preventDefault(); if (valid) invite.mutate(); }}>
        <TextInput label={t("admin.email")} type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <RoleFields role={role} departmentId={scope} departments={depts.data ?? []} onChange={(r, d) => { setRole(r); setScope(d); }} />
        <SelectInput label={t("admin.department")} value={dept} onChange={(e) => setDept(e.target.value)}>
          <option value="">—</option>
          {(depts.data ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
        </SelectInput>
        <Button type="submit" variant="primary" busy={invite.isPending} disabled={!valid}>{t("admin.invite")}</Button>
      </form>
      {last?.token ? <p className="notice small" role="status">{last.email} — {t("admin.codeOnce")} <code>{last.token}</code></p> : null}
      <p className="muted small">{t("admin.inviteHint")}</p>
      <Query q={list} empty={(d) => d.length === 0}>
        {(rows) => (
          <DataTable caption={t("admin.invitationsTable")} rows={rows} rowKey={(i) => i.id} columns={[
            { header: t("admin.email"), cell: (i) => i.email },
            { header: t("common.status"), cell: (i) => <Badge value={i.status} /> },
            { header: t("admin.expires"), cell: (i) => <DateTime iso={i.expires_at} /> },
            { header: t("common.actions"), cell: (i) => (i.status === "PENDING" ? <Button onClick={() => setRevoking(i)}>{t("admin.revokeInvite")}</Button> : null) },
          ]} />
        )}
      </Query>
      <ConfirmDialog open={!!revoking} message={t("admin.revokeConfirm", { email: revoking?.email ?? "" })}
        confirmLabel={t("admin.revokeInvite")} busy={revoke.isPending}
        onConfirm={() => revoking && revoke.mutate(revoking.id)} onClose={() => setRevoking(null)} />
    </Card>
  );
}
