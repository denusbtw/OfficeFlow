import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { get } from "../../api/client";
import type { EventT, FinanceRequest, Page } from "../../api/types";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { DateTime, Money } from "../../ui/format";
import { Badge, Card, Empty, Query } from "../../ui/ui";
import { useApprover } from "../finance/approver";

/** Everything waiting for this person's decision, from each module that has approvals. */
export function Approvals() {
  const { t } = useI18n();
  const s = useSession();
  const events = s.moduleOn("events") && s.can("events.approve");
  const finance = useApprover();
  const ev = useQuery({
    queryKey: ["events", "PENDING_APPROVAL"], enabled: events,
    queryFn: () => get<Page<EventT>>("events", { status: "PENDING_APPROVAL", limit: 10 }),
  });
  const fr = useQuery({
    queryKey: ["finance", "inbox"], enabled: finance,
    queryFn: () => get<Page<FinanceRequest>>("finance/requests", { awaiting_my_approval: true, limit: 10 }),
  });
  if (!events && !finance) return null;
  const allEmpty = (!events || (ev.data?.items.length === 0 && !ev.error)) && (!finance || (fr.data?.items.length === 0 && !fr.error));
  const total = (events ? ev.data?.total ?? 0 : 0) + (finance ? fr.data?.total ?? 0 : 0);
  return (
    <Card className="activity-approvals" title={t("activity.approvals")} actions={total > 0 ? <span className="activity-approval-count num">{total}</span> : undefined}>
      {allEmpty ? <Empty>{t("activity.noApprovals")}</Empty> : null}
      {events ? (
        <Query q={ev}>
          {(d) => d.items.length ? <section className="activity-approval-group"><div className="activity-approval-heading"><h3>{t("nav.events")}</h3><span className="muted small num">{d.total}</span></div><ul className="list">{d.items.map((e) => <li key={e.id}><Link to={`/events/${e.id}`}>{e.title}</Link><div className="row"><Badge value={e.status}/><span className="muted small"><DateTime iso={e.starts_at} /></span></div></li>)}</ul></section> : null}
        </Query>
      ) : null}
      {finance ? (
        <Query q={fr}>
          {(d) => d.items.length ? <section className="activity-approval-group"><div className="activity-approval-heading"><h3>{t("nav.finance")}</h3><span className="muted small num">{d.total}</span></div><ul className="list">{d.items.map((r) => <li key={r.id}><Link to={`/finance/${r.id}`}>{r.title}</Link><div className="row"><Badge value={r.status}/><Money minor={r.estimated_amount_minor} currency={r.currency} /></div></li>)}</ul></section> : null}
        </Query>
      ) : null}
    </Card>
  );
}
