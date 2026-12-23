import { useState } from "react";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { Forbidden, PageHeader, TabPanel, Tabs } from "../../ui/ui";
import { Calendars } from "./Calendars";
import { Jobs, Outbox } from "./Delivery";
import "./integrations.css";
import { Telegram } from "./Telegram";
import { Tokens } from "./Tokens";
import { Webhooks } from "./Webhooks";

type Tab = "webhooks" | "tokens" | "calendars" | "telegram" | "outbox" | "jobs";

export function Integrations() {
  const { t } = useI18n();
  const s = useSession();
  const tabs = ([
    { id: "webhooks", label: t("integrations.webhooks"), show: s.can("integrations.manage_webhooks") },
    { id: "tokens", label: t("integrations.tokens"), show: s.can("integrations.manage_api_tokens") },
    { id: "calendars", label: t("integrations.calendars"), show: s.can("integrations.manage_calendars") },
    { id: "telegram", label: t("integrations.telegram"), show: s.can("integrations.manage_telegram") },
    { id: "outbox", label: t("integrations.outbox"), show: s.can("outbox.operate") },
    { id: "jobs", label: t("integrations.jobs"), show: s.me.is_platform_operator === true },
  ] as { id: Tab; label: string; show: boolean }[]).filter((x) => x.show);
  const [selected, setTab] = useState<Tab | undefined>(tabs[0]?.id);
  const tab = tabs.some((entry) => entry.id === selected) ? selected : tabs[0]?.id;
  if (!tab) return <Forbidden />;
  return (
    <>
      <PageHeader title={t("integrations.title")}><p className="muted">{t("integrations.subtitle")}</p></PageHeader>
      <Tabs idPrefix="integrations" label={t("integrations.title")} tabs={tabs} value={tab} onChange={setTab} />
      <TabPanel idPrefix="integrations" id={tab} active>
      {tab === "webhooks" ? <Webhooks /> : null}
      {tab === "tokens" ? <Tokens /> : null}
      {tab === "calendars" ? <Calendars /> : null}
      {tab === "telegram" ? <Telegram /> : null}
      {tab === "outbox" ? <Outbox /> : null}
      {tab === "jobs" ? <Jobs /> : null}
      </TabPanel>
    </>
  );
}
