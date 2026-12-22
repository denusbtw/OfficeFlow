import type { Department, Role } from "../../api/types";
import { roleLabel, useI18n } from "../../i18n";

export const ROLES: Role[] = ["org_admin", "department_manager", "event_organizer", "office_manager", "finance_approver", "employee"];

/** Only department_manager works inside a department: it needs one, and the server refuses one for any other role. */
const scoped = (role: Role) => role === "department_manager";
export const scopeError = (role: Role, departmentId: string) => scoped(role) && !departmentId;

export function RoleFields({ role, departmentId, departments, onChange }: {
  role: Role; departmentId: string; departments: Department[];
  onChange: (role: Role, departmentId: string) => void;
}) {
  const { t, locale } = useI18n();
  return (
    <>
      <select aria-label={t("admin.role")} value={role}
        onChange={(e) => onChange(e.target.value as Role, scoped(e.target.value as Role) ? departmentId : "")}>
        {ROLES.map((x) => <option key={x} value={x}>{roleLabel(x, locale)}</option>)}
      </select>
      <select aria-label={t("admin.roleScope")} value={departmentId} disabled={!scoped(role)}
        onChange={(e) => onChange(role, e.target.value)}>
        <option value="">{t("admin.wholeOrg")}</option>
        {departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
      </select>
      {scopeError(role, departmentId) ? <span className="error-text small">{t("admin.scopeRequired")}</span> : null}
    </>
  );
}
