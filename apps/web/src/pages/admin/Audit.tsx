import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { get } from "../../api/client";
import type { AuditEvent, Page } from "../../api/types";
import { useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Card, DataTable, Pagination, Query, TextInput } from "../../ui/ui";

const LIMIT = 25;

export function Audit() {
  const { t } = useI18n();
  const [offset, setOffset] = useState(0);
  const [entity, setEntity] = useState("");
  const [id, setId] = useState("");
  const entityId = id.trim() || undefined;
  const q = useQuery({
    queryKey: ["audit", entity, entityId, offset],
    queryFn: () => get<Page<AuditEvent>>("audit-events", { entity_type: entity.trim() || undefined, entity_id: entityId, limit: LIMIT, offset }),
  });
  return (
    <Card className="admin-audit-card" title={t("admin.audit")} actions={q.data ? <span className="admin-visible-count num">{q.data.total}</span> : undefined}>
      <div className="form-row admin-form-toolbar">
        <TextInput label={t("admin.entityType")} placeholder={t("admin.entityTypeHint")} maxLength={50} value={entity} onChange={(e) => { setEntity(e.target.value); setOffset(0); }} />
        <TextInput label={t("admin.entityId")} maxLength={64} value={id} onChange={(e) => { setId(e.target.value); setOffset(0); }} />
      </div>
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <DataTable caption={t("admin.audit")} rows={d.items} rowKey={(a) => String(a.id)} columns={[
              { header: t("admin.when"), cell: (a) => <DateTime iso={a.created_at} /> },
              { header: t("admin.action"), cell: (a) => <code>{a.action}</code> },
              { header: t("admin.entity"), cell: (a) => <>{a.entity_type}{a.entity_id ? <span className="muted small" title={a.entity_id}> {a.entity_id.slice(0, 8)}</span> : null}</> },
              { header: t("admin.actor"), cell: (a) => <span className="muted small">{a.actor_user_id?.slice(0, 8) ?? "—"}</span> },
              { header: t("admin.details"), cell: (a) => <details className="admin-audit-details"><summary>{t("admin.details")}</summary><pre><code className="small">{JSON.stringify(a.data, null, 2)}</code></pre></details> },
              { header: t("admin.correlation"), cell: (a) => <span className="muted small">{a.correlation_id?.slice(0, 12) ?? "—"}</span> },
            ]} />
            <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
    </Card>
  );
}
