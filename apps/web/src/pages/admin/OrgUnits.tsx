import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { del, errorMessage, get, post } from "../../api/client";
import type { Member, OrgUnit, OrgUnitMember, Page } from "../../api/types";
import { enumLabel, useI18n } from "../../i18n";
import { Badge, Button, Card, ConfirmButton, DataTable, Dialog, Query, SelectInput, TextInput, useToast } from "../../ui/ui";

const UNIT_TYPES = ["BRANCH", "OFFICE", "FLOOR", "TEAM"] as const;

export function OrgUnits() {
  const { t, locale } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [creating, setCreating] = useState(false);
  const [selected, setSelected] = useState<OrgUnit | null>(null);
  const [f, setF] = useState({ unit_type: "OFFICE", name: "", code: "", location: "", parent_id: "" });

  const q = useQuery({
    queryKey: ["org-units"],
    queryFn: () => get<OrgUnit[]>("organizations/current/org-units"),
  });

  const create = useMutation({
    mutationFn: () =>
      post<OrgUnit>("organizations/current/org-units", {
        unit_type: f.unit_type,
        name: f.name.trim(),
        code: f.code.trim() || null,
        location: f.location.trim() || null,
        parent_id: f.parent_id || null,
      }),
    onSuccess: () => {
      toast(t("admin.unitAdded"));
      setF({ unit_type: "OFFICE", name: "", code: "", location: "", parent_id: "" });
      setCreating(false);
      void qc.invalidateQueries({ queryKey: ["org-units"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const remove = useMutation({
    mutationFn: (id: string) => del(`organizations/current/org-units/${id}`),
    onSuccess: () => {
      toast(t("common.saved"));
      void qc.invalidateQueries({ queryKey: ["org-units"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const parentName = (id: string | null | undefined) => q.data?.find((u) => u.id === id)?.name ?? "—";

  return (
    <div className="stack">
      <Card
        title={t("admin.orgUnits")}
        actions={<Button variant="primary" onClick={() => setCreating(true)}>{t("admin.newOrgUnit")}</Button>}
      >
        <Query q={q} empty={(d) => d.length === 0}>
          {(rows) => (
            <DataTable
              caption={t("admin.orgUnits")}
              rows={rows}
              rowKey={(u) => u.id}
              columns={[
                { header: t("admin.name"), cell: (u) => u.name },
                { header: t("admin.unitType"), cell: (u) => <Badge value={u.unit_type} /> },
                { header: t("admin.unitCode"), cell: (u) => u.code || "—" },
                { header: t("admin.parent"), cell: (u) => parentName(u.parent_id) },
                { header: t("admin.unitLocation"), cell: (u) => u.location || "—" },
                {
                  header: t("common.actions"),
                  cell: (u) => (
                    <span className="row">
                      <Button variant="ghost" onClick={() => setSelected(u)}>{t("admin.unitMembers")}</Button>
                      <ConfirmButton message={t("admin.deleteNamed", { name: u.name })} onConfirm={() => remove.mutate(u.id)}>
                        {t("common.delete")}
                      </ConfirmButton>
                    </span>
                  ),
                },
              ]}
            />
          )}
        </Query>
      </Card>

      <Dialog
        open={creating}
        title={t("admin.newOrgUnit")}
        onClose={() => setCreating(false)}
        footer={
          <>
            <Button onClick={() => setCreating(false)}>{t("common.cancel")}</Button>
            <Button variant="primary" disabled={!f.name.trim()} busy={create.isPending} onClick={() => create.mutate()}>
              {t("common.add")}
            </Button>
          </>
        }
      >
        <div className="stack">
          <SelectInput label={t("admin.unitType")} value={f.unit_type} onChange={(e) => setF({ ...f, unit_type: e.target.value })}>
            {UNIT_TYPES.map((ut) => <option key={ut} value={ut}>{enumLabel(ut, locale)}</option>)}
          </SelectInput>
          <TextInput label={t("admin.name")} required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
          <div className="form-row">
            <TextInput label={t("admin.unitCode")} value={f.code} onChange={(e) => setF({ ...f, code: e.target.value })} />
            <TextInput label={t("admin.unitLocation")} value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} />
          </div>
          <SelectInput label={t("admin.parent")} value={f.parent_id} onChange={(e) => setF({ ...f, parent_id: e.target.value })}>
            <option value="">{t("common.none")}</option>
            {(q.data ?? []).map((u) => <option key={u.id} value={u.id}>{u.name} ({enumLabel(u.unit_type, locale)})</option>)}
          </SelectInput>
        </div>
      </Dialog>

      {selected ? <UnitMembersDialog unit={selected} onClose={() => setSelected(null)} /> : null}
    </div>
  );
}

function UnitMembersDialog({ unit, onClose }: { unit: OrgUnit; onClose: () => void }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [userId, setUserId] = useState("");
  const [roleInUnit, setRoleInUnit] = useState("MEMBER");

  const membersQ = useQuery({
    queryKey: ["org-units", unit.id, "members"],
    queryFn: () => get<OrgUnitMember[]>(`organizations/current/org-units/${unit.id}/members`),
  });
  const orgMembersQ = useQuery({
    queryKey: ["members", "all"],
    queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }),
  });

  const add = useMutation({
    mutationFn: () => post(`organizations/current/org-units/${unit.id}/members`, { user_id: userId, role_in_unit: roleInUnit }),
    onSuccess: () => {
      toast(t("common.saved"));
      setUserId("");
      void qc.invalidateQueries({ queryKey: ["org-units", unit.id, "members"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const nameOf = (uid: string) => orgMembersQ.data?.items.find((m) => m.user_id === uid)?.full_name ?? uid.slice(0, 8);

  return (
    <Dialog open title={`${unit.name} — ${t("admin.unitMembers")}`} onClose={onClose}>
      <div className="stack">
        <Query q={membersQ} empty={(r) => r.length === 0}>
          {(rows) => (
            <ul className="list">
              {rows.map((m) => (
                <li key={m.user_id} className="row between">
                  <span>{nameOf(m.user_id)}</span>
                  <Badge value={m.role_in_unit} />
                </li>
              ))}
            </ul>
          )}
        </Query>
        <div className="form-row">
          <SelectInput label={t("admin.unitAddMember")} value={userId} onChange={(e) => setUserId(e.target.value)}>
            <option value="">—</option>
            {(orgMembersQ.data?.items ?? []).filter((m) => m.status === "ACTIVE").map((m) => (
              <option key={m.user_id} value={m.user_id}>{m.full_name}</option>
            ))}
          </SelectInput>
          <TextInput label={t("admin.unitRole")} value={roleInUnit} onChange={(e) => setRoleInUnit(e.target.value)} />
        </div>
        <Button variant="primary" disabled={!userId} busy={add.isPending} onClick={() => add.mutate()}>
          {t("common.add")}
        </Button>
      </div>
    </Dialog>
  );
}
