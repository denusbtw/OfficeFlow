import { useQuery } from "@tanstack/react-query";
import { get } from "../../api/client";
import type { RolePermissions } from "../../api/types";
import { roleLabel, useI18n } from "../../i18n";
import { Card, Query } from "../../ui/ui";

export function RoleMatrix() {
  const { t, locale } = useI18n();
  const q = useQuery({ queryKey: ["roles"], queryFn: () => get<RolePermissions[]>("roles") });
  return (
    <Card>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="list">
            {rows.map((r) => (
              <li key={r.role}>
                <details>
                  <summary><strong>{roleLabel(r.role, locale)}</strong> <span className="muted small">{t("admin.permission")}: {r.permissions.length}</span></summary>
                  <ul className="small">{r.permissions.map((p) => <li key={p}><code>{p}</code></li>)}</ul>
                </details>
              </li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}
