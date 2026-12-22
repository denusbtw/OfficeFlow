import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { get } from "../../api/client";
import type { EventT, FinanceRequest, Page } from "../../api/types";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { DateTime, Money } from "../../ui/format";
import { Card, Query } from "../../ui/ui";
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
  return (
    <Card title={t("activity.approvals")}>
      {events ? (
        <Query q={ev} empty={(d) => d.items.length === 0}>
          {(d) => <ul className="list">{d.items.map((e) => <li key={e.id}><Link to={`/events/${e.id}`}>{e.title}</Link> <span className="muted small"><DateTime iso={e.starts_at} /></span></li>)}</ul>}
        </Query>
      ) : null}
      {finance ? (
        <Query q={fr} empty={(d) => d.items.length === 0}>
          {(d) => <ul className="list">{d.items.map((r) => <li key={r.id} className="row between"><Link to={`/finance/${r.id}`}>{r.title}</Link><Money minor={r.estimated_amount_minor} currency={r.currency} /></li>)}</ul>}
        </Query>
      ) : null}
    </Card>
  );
}
