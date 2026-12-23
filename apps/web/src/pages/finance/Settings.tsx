import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, patch, post } from "../../api/client";
import type { Category, Delegation, Department, Member, Page, Policy, Role } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { zonedToIso } from "../../app/time";
import { enumLabel, roleLabel, useI18n } from "../../i18n";
import { DateTime, Money } from "../../ui/format";
import { Button, Card, ConfirmButton, DataTable, Dialog, Query, SelectInput, TextInput, useToast } from "../../ui/ui";
import { parseAmount, parseNonNegative } from "./amount";
import { inDepartment, stepScope } from "./approver";

const STEP_ROLES: Role[] = ["department_manager", "finance_approver", "org_admin"];

export function FinanceSettings() {
  const s = useSession();
  return (
    <>
      {s.can("finance.manage_policies") ? <><Categories /><Policies /></> : null}
      {s.can("finance.approve") ? <Delegations /> : null}
    </>
  );
}

function useSave(done?: () => void) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: (run: () => Promise<unknown>) => run(),
    onSuccess: () => { toast(t("common.saved")); void qc.invalidateQueries({ queryKey: ["finance"] }); done?.(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
}

function Categories() {
  const { t } = useI18n();
  const [name, setName] = useState("");
  const q = useQuery({ queryKey: ["finance", "categories", "all"], queryFn: () => get<Category[]>("finance/categories", { include_archived: true }) });
  const save = useSave(() => setName(""));
  return (
    <Card title={t("finance.categories")}>
      <div className="row">
        <TextInput label={t("finance.newCategory")} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
        <Button variant="primary" disabled={!name.trim()} busy={save.isPending}
          onClick={() => save.mutate(() => post("finance/categories", { name: name.trim() }))}>{t("common.add")}</Button>
      </div>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="list">
            {rows.map((c) => (
              <li key={c.id} className="row between">
                <span>{c.name} {c.archived ? <span className="badge badge-muted">{t("finance.archived")}</span> : null}</span>
                <Button variant="ghost" onClick={() => save.mutate(() => patch(`finance/categories/${c.id}`, { archived: !c.archived }))}>
                  {t(c.archived ? "finance.restore" : "finance.archive")}
                </Button>
              </li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}

function Policies() {
  const { t, locale } = useI18n();
  const [creating, setCreating] = useState(false);
  const q = useQuery({ queryKey: ["finance", "policies"], queryFn: () => get<Policy[]>("finance/policies") });
  const save = useSave();
  return (
    <Card title={t("finance.policies")} actions={<Button variant="primary" onClick={() => setCreating(true)}>{t("finance.newPolicy")}</Button>}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <DataTable caption={t("finance.policies")} rows={rows} rowKey={(p) => p.id} columns={[
            { header: t("finance.name"), cell: (p) => p.name },
            { header: t("finance.priority"), numeric: true, cell: (p) => p.priority },
            { header: t("finance.band"), cell: (p) => <><Money minor={p.min_amount_minor} currency={p.currency} /> – <Money minor={p.max_amount_minor} currency={p.currency} /></> },
            { header: t("finance.chain"), cell: (p) => p.steps.map((st) => `${roleLabel(st.role, locale)} (${enumLabel(st.scope, locale)})`).join(" → ") },
            { header: t("common.status"), cell: (p) => enumLabel(p.active ? "ACTIVE" : "INACTIVE", locale) },
            { header: t("common.actions"), cell: (p) => (p.active
              ? <ConfirmButton message={t("finance.deactivatePolicy", { name: p.name })} onConfirm={() => save.mutate(() => patch(`finance/policies/${p.id}`, { active: false }))}>{t("finance.deactivate")}</ConfirmButton>
              : <Button onClick={() => save.mutate(() => patch(`finance/policies/${p.id}`, { active: true }))}>{t("finance.activate")}</Button>) },
          ]} />
        )}
      </Query>
      {creating ? <PolicyDialog onClose={() => setCreating(false)} /> : null}
    </Card>
  );
}

function PolicyDialog({ onClose }: { onClose: () => void }) {
  const { t, locale } = useI18n();
  const { currency } = useOrgFormat();
  const departments = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments") });
  const categories = useQuery({ queryKey: ["finance", "categories"], queryFn: () => get<Category[]>("finance/categories") });
  const [f, setF] = useState({ name: "", priority: "100", min: "0", max: "", category: "", department: "" });
  const [steps, setSteps] = useState([{ role: "finance_approver" as Role, scope: "ORGANIZATION" }]);
  const min = parseNonNegative(f.min, currency);
  const max = f.max.trim() ? parseAmount(f.max, currency) : null;
  const bandBad = (!!f.max.trim() && max === null) || (max !== null && min !== null && max <= min);
  const priority = /^\d+$/.test(f.priority) && Number(f.priority) <= 10000 ? Number(f.priority) : null;
  const save = useSave(onClose);
  const ok = !!f.name.trim() && priority !== null && min !== null && !bandBad;
  return (
    <Dialog open title={t("finance.newPolicy")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!ok} busy={save.isPending} onClick={() => save.mutate(() => post("finance/policies", {
          name: f.name.trim(), priority, currency, min_amount_minor: min, max_amount_minor: max,
          category_id: f.category || null, department_id: f.department || null, steps,
        }))}>{t("common.save")}</Button>
      </>
    }>
      <TextInput label={t("finance.name")} required value={f.name} maxLength={200} onChange={(e) => setF({ ...f, name: e.target.value })} />
      <TextInput label={t("finance.priority")} hint={t("finance.priorityHint")} type="number" min={0} max={10000} value={f.priority} onChange={(e) => setF({ ...f, priority: e.target.value })} />
      <TextInput label={t("finance.minAmount", { currency })} inputMode="decimal" value={f.min} onChange={(e) => setF({ ...f, min: e.target.value })}
        error={min === null ? t("finance.amountInvalid") : null} />
      <TextInput label={t("finance.maxAmount", { currency })} inputMode="decimal" value={f.max} onChange={(e) => setF({ ...f, max: e.target.value })}
        error={bandBad ? t("finance.bandInvalid") : null} />
      <SelectInput label={t("finance.category")} value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })}>
        <option value="">{t("finance.allCategories")}</option>
        {(categories.data ?? []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
      </SelectInput>
      <SelectInput label={t("finance.department")} value={f.department} onChange={(e) => setF({ ...f, department: e.target.value })}>
        <option value="">{t("finance.wholeOrg")}</option>
        {(departments.data ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
      </SelectInput>
      {steps.map((st, i) => (
        <fieldset key={i}>
          <legend>{t("finance.stepNumber", { n: i + 1 })}</legend>
          <SelectInput label={t("finance.approverRole")} value={st.role} 
            onChange={(e) => { const role = e.target.value as Role; setSteps(steps.map((x, j) => j === i ? { role, scope: stepScope(role, x.scope) } : x)); }}>
            {STEP_ROLES.map((r) => <option key={r} value={r}>{roleLabel(r, locale)}</option>)}
          </SelectInput>
          <SelectInput label={t("finance.scope")} value={st.scope} disabled={inDepartment(st.role)} onChange={(e) => setSteps(steps.map((x, j) => j === i ? { ...x, scope: e.target.value } : x))}>
            <option value="ORGANIZATION">{enumLabel("ORGANIZATION", locale)}</option>
            <option value="REQUEST_DEPARTMENT">{enumLabel("REQUEST_DEPARTMENT", locale)}</option>
          </SelectInput>
          {steps.length > 1 ? <Button variant="ghost" onClick={() => setSteps(steps.filter((_, j) => j !== i))}>{t("finance.removeStep")}</Button> : null}
        </fieldset>
      ))}
      {steps.length < 5 ? <Button onClick={() => setSteps([...steps, { role: "org_admin", scope: "ORGANIZATION" }])}>{t("finance.addStep")}</Button> : null}
    </Dialog>
  );
}

function Delegations() {
  const { t } = useI18n();
  const s = useSession();
  const { tz } = useOrgFormat();
  const [f, setF] = useState({ user: "", from: "", to: "" });
  const members = useQuery({ queryKey: ["members", "all"], queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }) });
  const q = useQuery({ queryKey: ["finance", "delegations"], queryFn: () => get<Delegation[]>("finance/delegations") });
  const save = useSave(() => setF({ user: "", from: "", to: "" }));
  const name = (id: string) => members.data?.items.find((m) => m.user_id === id)?.full_name ?? id;
  const periodBad = !!f.from && !!f.to && f.to <= f.from;
  return (
    <Card title={t("finance.delegations")}>
      <p className="muted small">{t("finance.delegationHint")}</p>
      <div className="row">
        <SelectInput label={t("finance.delegate")} value={f.user} onChange={(e) => setF({ ...f, user: e.target.value })}>
          <option value="">—</option>
          {(members.data?.items ?? []).filter((m) => m.status === "ACTIVE" && m.user_id !== s.me.user.id).map((m) => <option key={m.user_id} value={m.user_id}>{m.full_name}</option>)}
        </SelectInput>
        <TextInput label={t("finance.startsAt", { tz })} type="datetime-local" value={f.from} onChange={(e) => setF({ ...f, from: e.target.value })} />
        <TextInput label={t("finance.endsAt", { tz })} type="datetime-local" value={f.to} onChange={(e) => setF({ ...f, to: e.target.value })}
          error={periodBad ? t("finance.periodInvalid") : null} />
        <Button variant="primary" disabled={!f.user || !f.from || !f.to || periodBad} busy={save.isPending}
          onClick={() => save.mutate(() => post("finance/delegations", { delegate_user_id: f.user, starts_at: zonedToIso(f.from, tz), ends_at: zonedToIso(f.to, tz) }))}>
          {t("finance.addDelegation")}
        </Button>
      </div>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <DataTable caption={t("finance.delegations")} rows={rows} rowKey={(d) => d.id} columns={[
            { header: t("finance.delegator"), cell: (d) => name(d.delegator_user_id) },
            { header: t("finance.delegate"), cell: (d) => name(d.delegate_user_id) },
            { header: t("finance.period"), cell: (d) => <><DateTime iso={d.starts_at} /> – <DateTime iso={d.ends_at} /></> },
            { header: t("common.actions"), cell: (d) => d.revoked_at ? t("finance.revoked")
              : d.delegator_user_id === s.me.user.id
                ? <ConfirmButton message={t("finance.revokeConfirm")} onConfirm={() => save.mutate(() => post(`finance/delegations/${d.id}/revoke`))}>{t("finance.revoke")}</ConfirmButton>
                : null },
          ]} />
        )}
      </Query>
    </Card>
  );
}
