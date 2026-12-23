import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { get } from "../../api/client";
import type { RolePermissions } from "../../api/types";
import { roleLabel, useI18n } from "../../i18n";
import { Card, Query, TextInput } from "../../ui/ui";

export function RoleMatrix() {
  const { t, locale } = useI18n();
  const [search, setSearch] = useState("");
  const q = useQuery({ queryKey: ["roles"], queryFn: () => get<RolePermissions[]>("roles") });
  return (
    <Card className="admin-role-card" title={t("admin.roles")}>
      <div className="admin-members-toolbar"><TextInput type="search" label={t("common.search")} value={search} onChange={(e) => setSearch(e.target.value)} /></div>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="list admin-role-grid">
            {rows.filter((r) => [roleLabel(r.role, locale), ...r.permissions].join(" ").toLocaleLowerCase().includes(search.trim().toLocaleLowerCase())).map((r) => (
              <li key={r.role}>
                <details>
                  <summary><strong>{roleLabel(r.role, locale)}</strong> <span className="admin-permission-count small num">{t("admin.permission")}: {r.permissions.length}</span></summary>
                  <ul className="admin-permission-list small">{r.permissions.map((p) => <li key={p}><code>{p}</code></li>)}</ul>
                </details>
              </li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}
