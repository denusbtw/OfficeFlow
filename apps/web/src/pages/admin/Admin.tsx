import { useState } from "react";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { Forbidden, PageHeader, TabPanel, Tabs } from "../../ui/ui";
import { Audit } from "./Audit";
import { Departments } from "./Departments";
import { Invitations } from "./Invitations";
import { Members } from "./Members";
import { Modules } from "./Modules";
import { OrgSettings } from "./OrgSettings";
import { OrgUnits } from "./OrgUnits";
import { RoleMatrix } from "./RoleMatrix";

export { ROLES } from "./roleFields";

type Tab = "org" | "departments" | "orgUnits" | "members" | "invite" | "modules" | "roles" | "audit";

const PANELS: Record<Tab, () => React.ReactNode> = {
  org: OrgSettings, departments: Departments, orgUnits: OrgUnits, members: Members, invite: Invitations,
  modules: Modules, roles: RoleMatrix, audit: Audit,
};

export function Admin() {
  const { t } = useI18n();
  const s = useSession();
  const tabs = ([
    { id: "org", label: t("admin.org"), show: s.canOrgWide("organization.manage") },
    { id: "departments", label: t("admin.departments"), show: s.canOrgWide("organization.manage") },
    { id: "orgUnits", label: t("admin.orgUnits"), show: s.canOrgWide("organization.manage") },
    { id: "members", label: t("admin.members"), show: s.can("users.assign_roles") || s.canOrgWide("organization.manage") },
    { id: "invite", label: t("admin.invitations"), show: s.can("users.invite") },
    { id: "modules", label: t("admin.modules"), show: s.canOrgWide("modules.configure") },
    { id: "roles", label: t("admin.roles"), show: s.can("users.assign_roles") || s.canOrgWide("organization.manage") },
    { id: "audit", label: t("admin.audit"), show: s.canOrgWide("organization.manage") },
  ] as { id: Tab; label: string; show: boolean }[]).filter((x) => x.show);
  const [picked, setTab] = useState<Tab>();
  const tab = (tabs.find((x) => x.id === picked) ?? tabs[0])?.id;
  if (!tab) return <Forbidden />;
  const Panel = PANELS[tab];
  return (
    <>
      <PageHeader title={t("admin.title")} />
      <Tabs idPrefix="admin" label={t("admin.title")} tabs={tabs} value={tab} onChange={setTab} />
      <TabPanel idPrefix="admin" id={tab} active><Panel /></TabPanel>
    </>
  );
}
