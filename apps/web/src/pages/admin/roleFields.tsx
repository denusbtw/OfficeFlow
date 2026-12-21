import type { Department, Role } from "../../api/types";
import { roleLabel, useI18n } from "../../i18n";

export const ROLES: Role[] = ["org_admin", "department_manager", "event_organizer", "office_manager", "finance_approver", "employee"];

/** The server refuses a department scope for org_admin and requires one for department_manager. */
export const scopeError = (role: Role, departmentId: string) => role === "department_manager" && !departmentId;

export function RoleFields({ role, departmentId, departments, onChange }: {
  role: Role; departmentId: string; departments: Department[];
  onChange: (role: Role, departmentId: string) => void;
}) {
  const { t, locale } = useI18n();
  return (
    <>
      <select aria-label={t("admin.role")} value={role}
        onChange={(e) => onChange(e.target.value as Role, e.target.value === "org_admin" ? "" : departmentId)}>
        {ROLES.map((x) => <option key={x} value={x}>{roleLabel(x, locale)}</option>)}
      </select>
      <select aria-label={t("admin.roleScope")} value={departmentId} disabled={role === "org_admin"}
        onChange={(e) => onChange(role, e.target.value)}>
        <option value="">{t("admin.wholeOrg")}</option>
        {departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
      </select>
      {scopeError(role, departmentId) ? <span className="error-text small">{t("admin.scopeRequired")}</span> : null}
    </>
  );
}
