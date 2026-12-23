import { useState } from "react";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { Button, Card, PageHeader, TabPanel, Tabs } from "../../ui/ui";
import { ApprovalsAndQuotas } from "./ApprovalsAndQuotas";
import { Catalog } from "./Catalog";
import { FindAndBook } from "./FindAndBook";
import { MaintenanceBlockDialog } from "./dialogs";
import { MyBookings } from "./MyBookings";
import { OfficeMap } from "./OfficeMap";
import "./resources.css";

export { bookingError, RESOURCE_TYPES } from "./common";

type Tab = "find" | "map" | "mine" | "approvals" | "catalog";

export function Resources() {
  const { t } = useI18n();
  const s = useSession();
  const [tab, setTab] = useState<Tab>("find");
  const [blocking, setBlocking] = useState(false);
  const manage = s.can("bookings.manage_resources");
  const tabs: { id: Tab; label: string }[] = [
    { id: "find", label: t("resources.findAndBook") },
    { id: "map", label: t("resources.map") },
    { id: "mine", label: t("resources.myBookings") },
    ...(manage ? [{ id: "approvals" as const, label: t("resources.approvalsQuotas") }] : []),
    { id: "catalog", label: t("resources.catalog") },
  ];
  return (
    <div className="resources-page">
      <PageHeader title={t("resources.title")}
        actions={manage ? <Button onClick={() => setBlocking(true)}>{t("resources.maintenanceBlock")}</Button> : null} />
      <Tabs idPrefix="res" label={t("resources.tabs")} tabs={tabs} value={tab} onChange={setTab} />
      <TabPanel idPrefix="res" id="find" active={tab === "find"}>
        {s.can("bookings.create") ? <FindAndBook /> : <Card><p className="muted">{t("state.forbidden")}</p></Card>}
      </TabPanel>
      <TabPanel idPrefix="res" id="map" active={tab === "map"}>
        <OfficeMap />
      </TabPanel>
      <TabPanel idPrefix="res" id="mine" active={tab === "mine"}>
        <MyBookings />
      </TabPanel>
      {manage ? (
        <TabPanel idPrefix="res" id="approvals" active={tab === "approvals"}>
          <ApprovalsAndQuotas />
        </TabPanel>
      ) : null}
      <TabPanel idPrefix="res" id="catalog" active={tab === "catalog"}>
        <Catalog />
      </TabPanel>
      {blocking ? <MaintenanceBlockDialog onClose={() => setBlocking(false)} /> : null}
    </div>
  );
}
