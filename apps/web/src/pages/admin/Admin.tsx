import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, patch, post, put } from "../../api/client";
import type { AuditEvent, Department, Invitation, Member, Module, Organization, Page, Role } from "../../api/types";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import {
  Badge, Button, Card, Dialog, Forbidden, PageHeader, Pagination, Query, SelectInput, Tabs, TextInput, useToast,
} from "../../ui/ui";

type Tab = "org" | "departments" | "members" | "invite" | "modules" | "audit";
export const ROLES: Role[] = ["org_admin", "department_manager", "event_organizer", "office_manager", "finance_approver", "employee"];

export function Admin() {
  const { t } = useI18n();
  const s = useSession();
  const tabs = ([
    { id: "org", label: "Organization", show: s.canOrgWide("organization.manage") },
    { id: "departments", label: "Departments", show: s.canOrgWide("organization.manage") },
    { id: "members", label: "Members and roles", show: s.can("users.assign_roles") || s.canOrgWide("organization.manage") },
    { id: "invite", label: "Invitations", show: s.can("users.invite") },
    { id: "modules", label: "Modules", show: s.canOrgWide("modules.configure") },
    { id: "audit", label: "Audit log", show: s.canOrgWide("organization.manage") },
  ] as { id: Tab; label: string; show: boolean }[]).filter((x) => x.show);
  const [tab, setTab] = useState<Tab | undefined>(tabs[0]?.id);
  if (!tabs.length || !tab) return <Forbidden />;
  return (
    <>
      <PageHeader title={t("admin.title")} />
      <Tabs label="Administration" tabs={tabs} value={tab} onChange={setTab} />
      {tab === "org" ? <OrgSettings /> : null}
      {tab === "departments" ? <Departments /> : null}
      {tab === "members" ? <Members /> : null}
      {tab === "invite" ? <Invite /> : null}
      {tab === "modules" ? <Modules /> : null}
      {tab === "audit" ? <Audit /> : null}
    </>
  );
}

function OrgSettings() {
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const org = s.organization!;
  const [f, setF] = useState({ name: org.name, timezone: org.timezone, currency: org.currency, locale: org.locale });
  const save = useMutation({
    mutationFn: () => patch<Organization>("organizations/current", f),
    onSuccess: () => { toast("Saved"); void qc.invalidateQueries({ queryKey: ["org"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const zones = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [org.timezone];
  return (
    <Card>
      <form className="stack narrow" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        <TextInput label="Name" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
        <SelectInput label="Time zone" value={f.timezone} onChange={(e) => setF({ ...f, timezone: e.target.value })}>
          {zones.map((z) => <option key={z} value={z}>{z}</option>)}
        </SelectInput>
        <TextInput label="Currency (ISO 4217)" value={f.currency} maxLength={3} pattern="[A-Z]{3}" onChange={(e) => setF({ ...f, currency: e.target.value.toUpperCase() })} />
        <SelectInput label="Default language" value={f.locale} onChange={(e) => setF({ ...f, locale: e.target.value })}>
          <option value="en">English</option><option value="uk">Українська</option>
        </SelectInput>
        <p className="muted small">Slug: {org.slug}</p>
        <Button type="submit" variant="primary" busy={save.isPending}>Save</Button>
      </form>
    </Card>
  );
}

function Departments() {
  const qc = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState("");
  const [parent, setParent] = useState("");
  const q = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments") });
  const create = useMutation({
    mutationFn: () => post<Department>("departments", { name: name.trim(), parent_id: parent || null }),
    onSuccess: () => { toast("Department added"); setName(""); void qc.invalidateQueries({ queryKey: ["departments"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card>
      <form className="form-row" onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }}>
        <TextInput label="New department" value={name} onChange={(e) => setName(e.target.value)} />
        <SelectInput label="Parent" value={parent} onChange={(e) => setParent(e.target.value)}>
          <option value="">—</option>
          {(q.data ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
        </SelectInput>
        <Button type="submit" variant="primary" disabled={!name.trim()} busy={create.isPending}>Add</Button>
      </form>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="list">
            {rows.map((d) => <li key={d.id}>{d.name}{d.parent_id ? <span className="muted small"> · in {rows.find((x) => x.id === d.parent_id)?.name}</span> : null}</li>)}
          </ul>
        )}
      </Query>
    </Card>
  );
}

const LIMIT = 25;

function Members() {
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
    <Card>
      <TextInput label="Search" type="search" value={query} onChange={(e) => { setQuery(e.target.value); setOffset(0); }} />
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Name</th><th>E-mail</th><th>Department</th><th>Roles</th><th>Status</th><th /></tr></thead>
                <tbody>
                  {d.items.map((m) => (
                    <tr key={m.membership_id}>
                      <td>{m.full_name}</td><td>{m.email}</td><td>{dept(m.department_id)}</td>
                      <td className="small">{m.roles.map((r) => `${r.role.replaceAll("_", " ")}${r.department_id ? ` (${dept(r.department_id)})` : ""}`).join(", ")}</td>
                      <td><Badge value={m.status} /></td>
                      <td><Button onClick={() => setEditing(m)}>Edit</Button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
      {editing ? <EditMember m={editing} departments={depts.data ?? []} onClose={() => setEditing(null)} /> : null}
    </Card>
  );
}

function EditMember({ m, departments, onClose }: { m: Member; departments: Department[]; onClose: () => void }) {
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const [deptId, setDeptId] = useState(m.department_id ?? "");
  const [roles, setRoles] = useState(m.roles.map((r) => ({ role: r.role, department_id: r.department_id ?? "" })));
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
    onSuccess: () => { toast("Member updated"); void qc.invalidateQueries({ queryKey: ["members"] }); onClose(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const status = useMutation({
    mutationFn: (st: string) => patch(`organizations/current/members/${m.membership_id}`, { status: st }),
    onSuccess: () => { toast("Status changed"); void qc.invalidateQueries({ queryKey: ["members"] }); onClose(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Dialog open title={m.full_name} onClose={onClose} footer={
      <>
        {m.user_id !== s.me.user.id ? (
          m.status === "ACTIVE"
            ? <Button variant="danger" busy={status.isPending} onClick={() => status.mutate("DEACTIVATED")}>Deactivate</Button>
            : <Button busy={status.isPending} onClick={() => status.mutate("ACTIVE")}>Reactivate</Button>
        ) : null}
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!roles.length} busy={save.isPending} onClick={() => save.mutate()}>Save</Button>
      </>
    }>
      <SelectInput label="Department" value={deptId} onChange={(e) => setDeptId(e.target.value)}>
        <option value="">—</option>
        {departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
      </SelectInput>
      {s.can("users.assign_roles") ? (
        <fieldset>
          <legend>Roles</legend>
          {roles.map((r, i) => (
            <div key={i} className="row">
              <select aria-label="Role" value={r.role} onChange={(e) => setRoles(roles.map((x, j) => (j === i ? { ...x, role: e.target.value as Role } : x)))}>
                {ROLES.map((x) => <option key={x} value={x}>{x.replaceAll("_", " ")}</option>)}
              </select>
              <select aria-label="Scope" value={r.department_id} onChange={(e) => setRoles(roles.map((x, j) => (j === i ? { ...x, department_id: e.target.value } : x)))}>
                <option value="">Whole organization</option>
                {departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
              </select>
              <Button variant="ghost" aria-label="Remove role" onClick={() => setRoles(roles.filter((_, j) => j !== i))}>✕</Button>
            </div>
          ))}
          <Button variant="ghost" onClick={() => setRoles([...roles, { role: "employee", department_id: "" }])}>Add role</Button>
        </fieldset>
      ) : null}
    </Dialog>
  );
}

function Invite() {
  const toast = useToast();
  const depts = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments") });
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("employee");
  const [dept, setDept] = useState("");
  const [sent, setSent] = useState<Invitation[]>([]);
  const invite = useMutation({
    mutationFn: () => post<Invitation>("organizations/current/invitations", {
      email: email.trim(), roles: [{ role, department_id: null }], department_id: dept || null,
    }),
    onSuccess: (inv) => { setSent([inv, ...sent]); setEmail(""); toast("Invitation created"); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card>
      <form className="form-row" onSubmit={(e) => { e.preventDefault(); if (email.includes("@")) invite.mutate(); }}>
        <TextInput label="E-mail" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <SelectInput label="Role" value={role} onChange={(e) => setRole(e.target.value as Role)}>
          {ROLES.map((x) => <option key={x} value={x}>{x.replaceAll("_", " ")}</option>)}
        </SelectInput>
        <SelectInput label="Department" value={dept} onChange={(e) => setDept(e.target.value)}>
          <option value="">—</option>
          {(depts.data ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
        </SelectInput>
        <Button type="submit" variant="primary" busy={invite.isPending} disabled={!email.includes("@")}>Invite</Button>
      </form>
      {sent.length ? (
        <ul className="list">
          {sent.map((i) => (
            <li key={i.id}>{i.email} <Badge value={i.status} /> <span className="muted small">expires <DateTime iso={i.expires_at} /></span>
              {i.token ? <div className="small">Invitation code (shown once; send it to the person): <code>{i.token}</code></div> : null}
            </li>
          ))}
        </ul>
      ) : <p className="muted small">The platform sends the invitation by e-mail when SMTP is configured.</p>}
    </Card>
  );
}

function Modules() {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["modules", "admin"], queryFn: () => get<Module[]>("modules") });
  const toggle = useMutation({
    mutationFn: (m: Module) => patch<Module>(`modules/${m.id}`, { enabled: !m.enabled }),
    onSuccess: (m) => {
      toast(`${m.id}: ${m.enabled ? "enabled" : "disabled"}`);
      void qc.invalidateQueries({ queryKey: ["modules"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card>
      <Query q={q}>
        {(rows) => (
          <ul className="list">
            {rows.map((m) => (
              <li key={m.id} className="row between">
                <span><strong>{m.id}</strong> <span className="muted small">v{m.version}{m.depends_on.length ? ` · needs ${m.depends_on.join(", ")}` : ""}</span><br /><span className="small">{m.description}</span></span>
                <label className="check">
                  <input type="checkbox" role="switch" checked={m.enabled} disabled={toggle.isPending} onChange={() => toggle.mutate(m)} />
                  {m.enabled ? "On" : "Off"}
                </label>
              </li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}

function Audit() {
  const [offset, setOffset] = useState(0);
  const [entity, setEntity] = useState("");
  const q = useQuery({
    queryKey: ["audit", entity, offset],
    queryFn: () => get<Page<AuditEvent>>("audit-events", { entity_type: entity || undefined, limit: LIMIT, offset }),
  });
  return (
    <Card>
      <TextInput label="Entity type" placeholder="event, finance_request, booking…" value={entity} onChange={(e) => { setEntity(e.target.value); setOffset(0); }} />
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <div className="table-wrap">
              <table>
                <thead><tr><th>When</th><th>Action</th><th>Entity</th><th>Correlation</th></tr></thead>
                <tbody>
                  {d.items.map((a) => (
                    <tr key={a.id}>
                      <td><DateTime iso={a.created_at} /></td><td><code>{a.action}</code></td>
                      <td>{a.entity_type}{a.entity_id ? <span className="muted small"> {a.entity_id.slice(0, 8)}</span> : null}</td>
                      <td className="muted small">{a.correlation_id?.slice(0, 12) ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
    </Card>
  );
}
