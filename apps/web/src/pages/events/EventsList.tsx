import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { get } from "../../api/client";
import type { EventT, Page } from "../../api/types";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { TimeRange } from "../../ui/format";
import { Badge, Card, PageHeader, Pagination, Query } from "../../ui/ui";

const STATUSES = ["", "DRAFT", "PENDING_APPROVAL", "APPROVED", "REJECTED", "SCHEDULED", "ACTIVE", "COMPLETED", "CANCELLED"];
const LIMIT = 20;

export function EventsList() {
  const { t } = useI18n();
  const s = useSession();
  const [status, setStatus] = useState("");
  const [mine, setMine] = useState(false);
  const [offset, setOffset] = useState(0);
  const q = useQuery({
    queryKey: ["events", "list", status, mine, offset],
    queryFn: () => get<Page<EventT>>("events", { status, mine, limit: LIMIT, offset }),
  });
  return (
    <>
      <PageHeader title={t("events.title")}
        actions={s.can("events.create") ? <Link className="btn btn-primary" to="/events/new">{t("events.new")}</Link> : null} />
      <Card>
        <div className="row">
          <label>{t("common.status")}{" "}
            <select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
              {STATUSES.map((x) => <option key={x} value={x}>{x ? x.replaceAll("_", " ").toLowerCase() : t("common.all")}</option>)}
            </select>
          </label>
          <label className="check"><input type="checkbox" checked={mine} onChange={(e) => { setMine(e.target.checked); setOffset(0); }} /> {t("events.mine")}</label>
        </div>
        <Query q={q} empty={(d) => d.items.length === 0}>
          {(d) => (
            <>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Title</th><th>When</th><th>Category</th><th>{t("common.status")}</th></tr></thead>
                  <tbody>
                    {d.items.map((e) => (
                      <tr key={e.id}>
                        <td><Link to={`/events/${e.id}`}>{e.title}</Link></td>
                        <td><TimeRange start={e.starts_at} end={e.ends_at} /></td>
                        <td>{e.category}</td>
                        <td><Badge value={e.status} /></td>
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
    </>
  );
}
