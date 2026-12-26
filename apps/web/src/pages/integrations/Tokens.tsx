import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { del, errorMessage, get, post } from "../../api/client";
import type { ApiToken } from "../../api/types";
import { toggled } from "../../app/lists";
import { isWhole } from "../../app/numbers";
import { useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import { NumberInput } from "../../ui/NumberInput";
import { Badge, Button, Card, ConfirmButton, Dialog, Query, TextInput, useToast } from "../../ui/ui";
import { OneTimeSecret } from "./OneTimeSecret";

export function Tokens() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [adding, setAdding] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const [f, setF] = useState({ name: "", scopes: [] as string[], days: "90" });
  const q = useQuery({ queryKey: ["tokens"], queryFn: () => get<ApiToken[]>("api-tokens") });
  const scopes = useQuery({ queryKey: ["tokens", "scopes"], queryFn: () => get<string[]>("api-tokens/scopes"), enabled: adding });
  const create = useMutation({
    mutationFn: () => post<ApiToken & { token: string }>("api-tokens", { name: f.name.trim(), scopes: f.scopes, expires_in_days: Number(f.days) }),
    onSuccess: (tk) => { setSecret(tk.token); setAdding(false); setF({ name: "", scopes: [], days: "90" }); void qc.invalidateQueries({ queryKey: ["tokens"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const rotate = useMutation({
    mutationFn: (id: string) => post<ApiToken & { token: string }>(`api-tokens/${id}/rotate`, {}),
    onSuccess: (tk) => { setSecret(tk.token); void qc.invalidateQueries({ queryKey: ["tokens"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const revoke = useMutation({
    mutationFn: (id: string) => del(`api-tokens/${id}`),
    onSuccess: () => { toast(t("integrations.tokenRevoked")); void qc.invalidateQueries({ queryKey: ["tokens"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card actions={<Button variant="primary" onClick={() => setAdding(true)}>{t("integrations.newToken")}</Button>}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <div className="table-wrap" role="region" aria-label={t("integrations.tokens")} tabIndex={0}>
            <table>
              <thead><tr><th>{t("integrations.tokenName")}</th><th>{t("integrations.prefix")}</th><th>{t("integrations.scopes")}</th><th>{t("integrations.expires")}</th><th>{t("integrations.lastUsed")}</th><th>{t("common.actions")}</th></tr></thead>
              <tbody>
                {rows.map((tk) => (
                  <tr key={tk.id}>
                    <td>{tk.name} {tk.revoked_at ? <Badge value="REVOKED" /> : null}</td><td><code>{tk.display_prefix}</code></td>
                    <td className="small">{tk.scopes.join(", ")}</td><td><DateTime iso={tk.expires_at} /></td><td><DateTime iso={tk.last_used_at} /></td>
                    <td className="row">
                      {!tk.revoked_at && new Date(tk.expires_at) > new Date() ? <Button onClick={() => rotate.mutate(tk.id)}>{t("integrations.rotate")}</Button> : null}
                      {!tk.revoked_at ? <ConfirmButton message={t("integrations.tokenRevokeConfirm")} onConfirm={() => revoke.mutate(tk.id)}>{t("integrations.revoke")}</ConfirmButton> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Query>
      <Dialog open={adding} title={t("integrations.newTokenTitle")} onClose={() => setAdding(false)} footer={
        <>
          <Button onClick={() => setAdding(false)}>{t("common.cancel")}</Button>
          <Button variant="primary" disabled={!f.name.trim() || !f.scopes.length || !isWhole(f.days, 1, 365)} busy={create.isPending} onClick={() => create.mutate()}>{t("common.create")}</Button>
        </>
      }>
        <TextInput label={t("integrations.tokenName")} maxLength={100} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
        <NumberInput label={t("integrations.expiresDays")} min={1} max={365} value={f.days} onChange={(days) => setF({ ...f, days })} />
        <fieldset>
          <legend>{t("integrations.scopesLeast")}</legend>
          <div className="scroll">
            {(scopes.data ?? []).map((x) => (
              <label key={x} className="check"><input type="checkbox" checked={f.scopes.includes(x)}
                onChange={() => setF({ ...f, scopes: toggled(f.scopes, x) })} /> <code>{x}</code></label>
            ))}
          </div>
        </fieldset>
      </Dialog>
      {secret ? <OneTimeSecret label={t("integrations.apiToken")} value={secret} onClose={() => setSecret(null)} /> : null}
    </Card>
  );
}
