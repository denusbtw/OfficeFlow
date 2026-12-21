import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { get } from "../../api/client";
import type { AuditEvent, Page } from "../../api/types";
import { useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Card, DataTable, Pagination, Query, TextInput } from "../../ui/ui";

const LIMIT = 25;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function Audit() {
  const { t } = useI18n();
  const [offset, setOffset] = useState(0);
  const [entity, setEntity] = useState("");
  const [id, setId] = useState("");
  const entityId = UUID.test(id.trim()) ? id.trim() : undefined;
  const q = useQuery({
    queryKey: ["audit", entity, entityId, offset],
    queryFn: () => get<Page<AuditEvent>>("audit-events", { entity_type: entity || undefined, entity_id: entityId, limit: LIMIT, offset }),
  });
  return (
    <Card>
      <div className="form-row">
        <TextInput label={t("admin.entityType")} placeholder={t("admin.entityTypeHint")} value={entity} onChange={(e) => { setEntity(e.target.value); setOffset(0); }} />
        <TextInput label={t("admin.entityId")} value={id} onChange={(e) => { setId(e.target.value); setOffset(0); }} />
      </div>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <DataTable caption={t("admin.audit")} rows={d.items} rowKey={(a) => String(a.id)} columns={[
              { header: t("admin.when"), cell: (a) => <DateTime iso={a.created_at} /> },
              { header: t("admin.action"), cell: (a) => <code>{a.action}</code> },
              { header: t("admin.entity"), cell: (a) => <>{a.entity_type}{a.entity_id ? <span className="muted small"> {a.entity_id.slice(0, 8)}</span> : null}</> },
              { header: t("admin.actor"), cell: (a) => <span className="muted small">{a.actor_user_id?.slice(0, 8) ?? "—"}</span> },
              { header: t("admin.details"), cell: (a) => <details><summary>{t("admin.details")}</summary><code className="small">{JSON.stringify(a.data)}</code></details> },
              { header: t("admin.correlation"), cell: (a) => <span className="muted small">{a.correlation_id?.slice(0, 12) ?? "—"}</span> },
            ]} />
            <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
    </Card>
  );
}
