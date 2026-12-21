import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { del, errorMessage, get, patch, post } from "../../api/client";
import type { TelegramStatus } from "../../api/types";
import { useSession } from "../../app/session";
import { useI18n, type Locale } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Button, Card, ConfirmButton, PageHeader, Query, SelectInput, useToast } from "../../ui/ui";

export function Account() {
  const { t, locale, setLocale } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const logoutAll = useMutation({
    mutationFn: () => post("auth/logout-all", undefined, { org: false }),
    onSuccess: () => {
      qc.setQueryData(["me"], null);
      qc.clear();
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <>
      <PageHeader title={t("account.title")} />
      <div className="grid-2">
        <Card title="Profile">
          <dl className="dl">
            <dt>Name</dt><dd>{s.me.user.full_name}</dd>
            <dt>E-mail</dt><dd>{s.me.user.email}</dd>
            <dt>Organization</dt><dd>{s.organization?.name}</dd>
            <dt>Roles</dt><dd>{(s.access?.roles ?? []).map((r) => r.role.replaceAll("_", " ")).join(", ") || "—"}</dd>
            <dt>Time zone</dt><dd>{s.organization?.timezone}</dd>
          </dl>
        </Card>
        <Card title="Preferences">
          <SelectInput label={t("nav.language")} value={locale} onChange={(e) => setLocale(e.target.value as Locale)}>
            <option value="en">English</option>
            <option value="uk">Українська</option>
          </SelectInput>
          <p className="muted small">Dates and times are shown in the organization's time zone.</p>
        </Card>
        <Card title={t("account.security")}>
          <p className="muted small">Revoke all active browser and mobile sessions for your account.</p>
          <ConfirmButton message={t("account.logoutAllConfirm")} busy={logoutAll.isPending} onConfirm={() => logoutAll.mutate()}>
            {t("account.logoutAll")}
          </ConfirmButton>
        </Card>
        <TelegramLink />
      </div>
    </>
  );
}

function TelegramLink() {
  const qc = useQueryClient();
  const toast = useToast();
  const [link, setLink] = useState<{ deep_link: string; expires_at: string } | null>(null);
  const q = useQuery({ queryKey: ["telegram", "me"], queryFn: () => get<TelegramStatus>("me/telegram") });
  const set = (st: TelegramStatus) => qc.setQueryData(["telegram", "me"], st);
  const code = useMutation({ mutationFn: () => post<{ deep_link: string; expires_at: string }>("me/telegram/link-code"), onSuccess: setLink, onError: (e) => toast(errorMessage(e), "bad") });
  const confirm = useMutation({ mutationFn: () => post<TelegramStatus>("me/telegram/confirm"), onSuccess: (st) => { set(st); setLink(null); toast("Telegram linked"); }, onError: (e) => toast(errorMessage(e), "bad") });
  const prefs = useMutation({ mutationFn: (on: boolean) => patch<TelegramStatus>("me/telegram", { notifications_enabled: on }), onSuccess: set, onError: (e) => toast(errorMessage(e), "bad") });
  const unlink = useMutation({ mutationFn: () => del("me/telegram"), onSuccess: () => { void q.refetch(); toast("Telegram unlinked"); }, onError: (e) => toast(errorMessage(e), "bad") });
  return (
    <Card title="Telegram">
      <Query q={q}>
        {(st) => !st.enabled ? <p className="muted">Telegram is not configured for this installation.</p> : st.linked ? (
          <div className="stack">
            <p>Linked to {st.linked.username ? `@${st.linked.username}` : st.linked.first_name} since <DateTime iso={st.linked.linked_at} />.</p>
            {st.linked.blocked ? <p className="notice warn">The bot cannot reach you: it was blocked in Telegram.</p> : null}
            <label className="check"><input type="checkbox" checked={st.linked.notifications_enabled} disabled={prefs.isPending}
              onChange={(e) => prefs.mutate(e.target.checked)} /> Send me notifications in Telegram</label>
            <ConfirmButton message="Unlink Telegram from your account?" onConfirm={() => unlink.mutate()}>Unlink</ConfirmButton>
          </div>
        ) : (
          <div className="stack">
            {st.pending ? (
              <>
                <p>Telegram user {st.pending.username ? `@${st.pending.username}` : st.pending.first_name} opened your link. Is this you?</p>
                <Button variant="primary" busy={confirm.isPending} onClick={() => confirm.mutate()}>Yes, link this account</Button>
              </>
            ) : link ? (
              <>
                <p>Open this link in Telegram and press Start, then come back and refresh:</p>
                <p><a href={link.deep_link} target="_blank" rel="noreferrer noopener">{link.deep_link}</a></p>
                <p className="muted small">Expires <DateTime iso={link.expires_at} />.</p>
                <Button onClick={() => void q.refetch()}>Refresh</Button>
              </>
            ) : (
              <Button variant="primary" busy={code.isPending} onClick={() => code.mutate()}>Link Telegram{st.bot_username ? ` (@${st.bot_username})` : ""}</Button>
            )}
          </div>
        )}
      </Query>
    </Card>
  );
}
