import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router";
import { errorMessage, post } from "../../api/client";
import { useI18n } from "../../i18n";
import { Button, Card, TextInput } from "../../ui/ui";

export const MIN_PASSWORD = 12; // same rule as the API

export function ForgotPassword() {
  const { t } = useI18n();
  const [email, setEmail] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await post("auth/password-reset", { email }, { org: false });
      setSent(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="auth">
      <Card title={t("auth.forgotTitle")}>
        {sent ? <p className="notice" role="status">{t("auth.forgotSent")}</p> : (
          <form onSubmit={submit} noValidate>
            <p className="muted">{t("auth.forgotIntro")}</p>
            <TextInput label={t("auth.email")} type="email" autoComplete="username" required
              value={email} onChange={(e) => setEmail(e.target.value)} />
            {error ? <p className="error-text" role="alert">{error}</p> : null}
            <Button type="submit" variant="primary" busy={busy} disabled={!email}>{t("auth.forgotSend")}</Button>
          </form>
        )}
        <p className="small"><Link to="/login">{t("auth.backToSignin")}</Link></p>
      </Card>
    </div>
  );
}

/** /reset-password#token=…: the token is in the fragment, so servers and logs never see it. */
export function ResetPassword() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const { hash } = useLocation();
  const token = new URLSearchParams(hash.slice(1)).get("token") ?? "";
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const short = password.length > 0 && password.length < MIN_PASSWORD;
  const differs = repeat.length > 0 && repeat !== password;
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await post("auth/password-reset/confirm", { token, new_password: password }, { org: false });
      setDone(true);
      // The server has ended every session, this browser's included.
      qc.setQueryData(["me"], null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="auth">
      <Card title={t("auth.resetTitle")}>
        {done ? <p className="notice" role="status">{t("auth.resetDone")}</p>
          : !token ? <p className="error-text" role="alert">{t("auth.resetNoToken")}</p> : (
            <form onSubmit={submit} noValidate>
              <TextInput label={t("auth.newPassword")} type="password" autoComplete="new-password" required
                hint={t("auth.passwordHint")} error={short ? t("auth.passwordHint") : null}
                value={password} onChange={(e) => setPassword(e.target.value)} />
              <TextInput label={t("auth.repeatPassword")} type="password" autoComplete="new-password" required
                error={differs ? t("auth.passwordsDiffer") : null}
                value={repeat} onChange={(e) => setRepeat(e.target.value)} />
              {error ? <p className="error-text" role="alert">{error}</p> : null}
              <Button type="submit" variant="primary" busy={busy}
                disabled={password.length < MIN_PASSWORD || repeat !== password}>{t("auth.resetSubmit")}</Button>
            </form>
          )}
        <p className="small">
          <Link to="/login">{t("auth.backToSignin")}</Link>
          {!done ? <> · <Link to="/forgot-password">{t("auth.forgotLink")}</Link></> : null}
        </p>
      </Card>
    </div>
  );
}
