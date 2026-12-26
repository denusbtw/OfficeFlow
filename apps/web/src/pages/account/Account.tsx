import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { del, errorMessage, get, patch, post } from "../../api/client";
import type { Preferences, TelegramStatus } from "../../api/types";
import { useSession } from "../../app/session";
import { MIN_PASSWORD } from "../auth/PasswordPages";
import { roleLabel, useI18n, type Locale } from "../../i18n";
import { DateTime } from "../../ui/format";
import { Button, Card, ConfirmButton, PageHeader, Query, SelectInput, TextInput, useToast } from "../../ui/ui";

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
        <Card title={t("account.profile")}>
          <dl className="dl">
            <dt>{t("account.name")}</dt><dd>{s.me.user.full_name}</dd>
            <dt>{t("account.email")}</dt><dd>{s.me.user.email}</dd>
            <dt>{t("account.organization")}</dt><dd>{s.organization?.name}</dd>
            <dt>{t("account.roles")}</dt><dd>{(s.access?.roles ?? []).map((r) => roleLabel(r.role, locale)).join(", ") || "—"}</dd>
            <dt>{t("account.timezone")}</dt><dd>{s.organization?.timezone}</dd>
          </dl>
        </Card>
        <Card title={t("account.preferences")}>
          <SelectInput label={t("nav.language")} value={locale} onChange={(e) => setLocale(e.target.value as Locale)}>
            <option value="en" lang="en">English</option>
            <option value="uk" lang="uk">Українська</option>
          </SelectInput>
          <EmailPreference />
          <p className="muted small">{t("account.tzNote")}</p>
        </Card>
        <Card title={t("account.security")}>
          <ChangePassword />
          <p className="muted small">{t("account.logoutAllHint")}</p>
          <ConfirmButton message={t("account.logoutAllConfirm")} busy={logoutAll.isPending} onConfirm={() => logoutAll.mutate()}>
            {t("account.logoutAll")}
          </ConfirmButton>
        </Card>
        <TelegramLink />
      </div>
    </>
  );
}

function ChangePassword() {
  const { t } = useI18n();
  const toast = useToast();
  const empty = { current: "", next: "", repeat: "" };
  const [f, setF] = useState(empty);
  const short = f.next.length > 0 && f.next.length < MIN_PASSWORD;
  const differs = f.repeat.length > 0 && f.repeat !== f.next;
  const save = useMutation({
    mutationFn: () => post("auth/me/password", { current_password: f.current, new_password: f.next }, { org: false }),
    onSuccess: () => { setF(empty); toast(t("account.passwordChanged")); },
  });
  return (
    <form noValidate onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <h3>{t("account.changePassword")}</h3>
      <p className="muted small">{t("account.changePasswordHint")}</p>
      <TextInput label={t("account.currentPassword")} type="password" autoComplete="current-password"
        value={f.current} onChange={(e) => setF({ ...f, current: e.target.value })} />
      <TextInput label={t("auth.newPassword")} type="password" autoComplete="new-password"
        hint={t("auth.passwordHint")} error={short ? t("auth.passwordHint") : null}
        value={f.next} onChange={(e) => setF({ ...f, next: e.target.value })} />
      <TextInput label={t("auth.repeatPassword")} type="password" autoComplete="new-password"
        error={differs ? t("auth.passwordsDiffer") : null}
        value={f.repeat} onChange={(e) => setF({ ...f, repeat: e.target.value })} />
      {save.error ? <p className="error-text" role="alert">{errorMessage(save.error)}</p> : null}
      <Button type="submit" busy={save.isPending}
        disabled={!f.current || f.next.length < MIN_PASSWORD || f.repeat !== f.next}>{t("account.changePassword")}</Button>
    </form>
  );
}

function EmailPreference() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["preferences"], queryFn: () => get<Preferences>("auth/me/preferences", undefined, { org: false }) });
  const save = useMutation({
    mutationFn: (on: boolean) => patch<Preferences>("auth/me/preferences", { email_notifications: on }, { org: false }),
    onSuccess: (p) => { qc.setQueryData(["preferences"], p); toast(t("common.saved")); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Query q={q}>
      {(p) => (
        <label className="check"><input type="checkbox" checked={!!p.email_notifications} disabled={save.isPending}
          onChange={(e) => save.mutate(e.target.checked)} /> {t("account.emailNotifications")}</label>
      )}
    </Query>
  );
}

function TelegramLink() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [link, setLink] = useState<{ deep_link: string; expires_at: string } | null>(null);
  const q = useQuery({ queryKey: ["telegram", "me"], queryFn: () => get<TelegramStatus>("me/telegram") });
  const set = (st: TelegramStatus) => qc.setQueryData(["telegram", "me"], st);
  const code = useMutation({ mutationFn: () => post<{ deep_link: string; expires_at: string }>("me/telegram/link-code"), onSuccess: setLink, onError: (e) => toast(errorMessage(e), "bad") });
  const confirm = useMutation({ mutationFn: () => post<TelegramStatus>("me/telegram/confirm"), onSuccess: (st) => { set(st); setLink(null); toast(t("account.tgLinkedDone")); }, onError: (e) => toast(errorMessage(e), "bad") });
  const prefs = useMutation({ mutationFn: (on: boolean) => patch<TelegramStatus>("me/telegram", { notifications_enabled: on }), onSuccess: set, onError: (e) => toast(errorMessage(e), "bad") });
  const unlink = useMutation({ mutationFn: () => del("me/telegram"), onSuccess: () => { void q.refetch(); toast(t("account.tgUnlinked")); }, onError: (e) => toast(errorMessage(e), "bad") });
  return (
    <Card title="Telegram">
      <Query q={q}>
        {(st) => !st.enabled ? <p className="muted">{t("account.tgOff")}</p> : st.linked ? (
          <div className="stack">
            <p>{t("account.tgLinked", { name: st.linked.username ? `@${st.linked.username}` : st.linked.first_name ?? "Telegram" })} {t("account.tgSince")} <DateTime iso={st.linked.linked_at} /></p>
            {st.profile_switch_available ? <p className="muted">{t(st.linked.active_profile === false ? "account.tgInactiveProfile" : "account.tgActiveProfile")}</p> : null}
            {st.linked.blocked ? <p className="notice warn">{t("account.tgBlocked")}</p> : null}
            <label className="check"><input type="checkbox" checked={st.linked.notifications_enabled} disabled={prefs.isPending}
              onChange={(e) => prefs.mutate(e.target.checked)} /> {t("account.tgNotify")}</label>
            <ConfirmButton message={t("account.tgUnlinkConfirm")} onConfirm={() => unlink.mutate()}>{t("account.tgUnlink")}</ConfirmButton>
          </div>
        ) : (
          <div className="stack">
            {st.pending ? (
              <>
                <p>{t("account.tgPending", { name: st.pending.username ? `@${st.pending.username}` : st.pending.first_name ?? "?" })}</p>
                <Button variant="primary" busy={confirm.isPending} onClick={() => confirm.mutate()}>{t("account.tgConfirm")}</Button>
              </>
            ) : link ? (
              <>
                <p>{t("account.tgOpen")}</p>
                <p><a href={link.deep_link} target="_blank" rel="noreferrer noopener">{link.deep_link}</a></p>
                <p className="muted small">{t("account.tgExpires")} <DateTime iso={link.expires_at} /></p>
                <Button onClick={() => void q.refetch()}>{t("account.tgRefresh")}</Button>
              </>
            ) : (
              <Button variant="primary" busy={code.isPending} onClick={() => code.mutate()}>{t("account.tgLink")}{st.bot_username ? ` (@${st.bot_username})` : ""}</Button>
            )}
          </div>
        )}
      </Query>
    </Card>
  );
}
