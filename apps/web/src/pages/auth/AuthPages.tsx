import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { errorMessage, post, setOrganization } from "../../api/client";
import type { Organization } from "../../api/types";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { Button, Card, TextInput } from "../../ui/ui";

function tokenSearch(search: string): string {
  const token = new URLSearchParams(search).get("token");
  return token ? `?token=${encodeURIComponent(token)}` : "";
}

export function Login({ expired }: { expired?: boolean }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const location = useLocation();
  const preserved = tokenSearch(location.search);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await post("auth/login", { email, password }, { org: false });
      await qc.invalidateQueries({ queryKey: ["me"] });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="auth">
      <Card title={t("auth.signin")}>
        {expired ? <p className="notice warn" role="alert">{t("auth.expired")}</p> : null}
        <form onSubmit={submit} noValidate>
          <TextInput label={t("auth.email")} type="email" autoComplete="username" required
            value={email} onChange={(e) => setEmail(e.target.value)} />
          <TextInput label={t("auth.password")} type="password" autoComplete="current-password" required
            value={password} onChange={(e) => setPassword(e.target.value)} />
          {error ? <p className="error-text" role="alert">{error}</p> : null}
          <Button type="submit" variant="primary" busy={busy} disabled={!email || !password}>{t("auth.signin")}</Button>
        </form>
        <p className="small"><Link to="/forgot-password">{t("auth.forgotLink")}</Link></p>
        <p className="small">{t("auth.noAccount")} <Link to={`/signup${preserved}`}>{t("auth.signup")}</Link></p>
      </Card>
    </div>
  );
}

export function Signup() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const nav = useNavigate();
  const location = useLocation();
  const preserved = tokenSearch(location.search);
  const [form, setForm] = useState({ full_name: "", email: "", password: "" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const short = form.password.length > 0 && form.password.length < 12;
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (short) return;
    setBusy(true);
    setError(null);
    try {
      await post("auth/signup", form, { org: false });
      await post("auth/login", { email: form.email, password: form.password }, { org: false });
      await qc.invalidateQueries({ queryKey: ["me"] });
      nav(preserved ? `/invite${preserved}` : "/");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="auth">
      <Card title={t("auth.signup")}>
        <form onSubmit={submit} noValidate>
          <TextInput label={t("auth.fullName")} required autoComplete="name" value={form.full_name}
            onChange={(e) => setForm({ ...form, full_name: e.target.value })} />
          <TextInput label={t("auth.email")} type="email" required autoComplete="email" value={form.email}
            onChange={(e) => setForm({ ...form, email: e.target.value })} />
          <TextInput label={t("auth.password")} type="password" required autoComplete="new-password"
            hint={t("auth.passwordHint")} error={short ? t("auth.passwordHint") : null}
            value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
          {error ? <p className="error-text" role="alert">{error}</p> : null}
          <Button type="submit" variant="primary" busy={busy}
            disabled={!form.full_name || !form.email || form.password.length < 12}>{t("auth.signup")}</Button>
        </form>
        <p className="small">{t("auth.haveAccount")} <Link to={`/login${preserved}`}>{t("auth.signin")}</Link></p>
      </Card>
    </div>
  );
}

const zoneList = (): string[] => {
  const all = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
  return all.includes("Europe/Kyiv") ? all : ["Europe/Kyiv", "UTC", ...all];
};

export function OrgSetup() {
  const { t, locale } = useI18n();
  const qc = useQueryClient();
  const [params] = useSearchParams();
  const [form, setForm] = useState({ name: "", slug: "", timezone: "Europe/Kyiv", currency: "UAH" });
  const [slugEdited, setSlugEdited] = useState(false);
  const [token, setToken] = useState(params.get("token") ?? "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const slugOk = /^[a-z0-9][a-z0-9-]{1,62}$/.test(form.slug); // same rule as the API

  // A signed-in person without an organization has no shell, so this is their only way out.
  async function signOut() {
    try {
      await post("auth/logout", undefined, { org: false });
    } finally {
      qc.setQueryData(["me"], null);
      qc.clear();
    }
  }

  async function create(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const org = await post<Organization>("organizations", { ...form, locale }, { org: false });
      setOrganization(org.id);
      await qc.invalidateQueries();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  async function accept(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await post<Organization>("invitations/accept", { token: token.trim() }, { org: false });
      setOrganization(r.id);
      await qc.invalidateQueries();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="auth">
      <div className="stack" style={{ maxWidth: 460, width: "100%" }}>
        <Card title={t("org.setupTitle")}>
          <p className="muted">{t("org.setupIntro")}</p>
          <form onSubmit={create}>
            <TextInput label={t("org.name")} required value={form.name}
              onChange={(e) => setForm({
                ...form, name: e.target.value,
                slug: slugEdited ? form.slug : e.target.value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 63).replace(/-$/, ""),
              })} />
            <TextInput label={t("org.slug")} required value={form.slug}
              error={form.slug && !slugOk ? t("org.slugRule") : null}
              onChange={(e) => { setSlugEdited(true); setForm({ ...form, slug: e.target.value }); }} />
            <div className="row">
              <label className="field">{t("org.timezone")}
                <select value={form.timezone} onChange={(e) => setForm({ ...form, timezone: e.target.value })}>
                  {zoneList().map((z) => <option key={z}>{z}</option>)}
                </select>
              </label>
              <label className="field">{t("org.currency")}
                <select value={form.currency} onChange={(e) => setForm({ ...form, currency: e.target.value })}>
                  {["UAH", "EUR", "USD", "PLN", "GBP"].map((c) => <option key={c}>{c}</option>)}
                </select>
              </label>
            </div>
            <Button type="submit" variant="primary" busy={busy} disabled={!form.name || !slugOk}>{t("common.create")}</Button>
          </form>
        </Card>
        <Card title={t("invite.title")}>
          <form onSubmit={accept}>
            <TextInput label={t("invite.token")} value={token} onChange={(e) => setToken(e.target.value)} />
            <Button type="submit" busy={busy} disabled={!token.trim()}>{t("invite.accept")}</Button>
          </form>
        </Card>
        {error ? <p className="error-text" role="alert">{error}</p> : null}
        <Button variant="ghost" onClick={() => void signOut()}>{t("auth.signOut")}</Button>
      </div>
    </div>
  );
}

/** /invite?token=… for a signed-in member of another organization. */
export function AcceptInvitation() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const s = useSession();
  const nav = useNavigate();
  const [params] = useSearchParams();
  const [token, setToken] = useState(params.get("token") ?? "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function accept(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await post<Organization>("invitations/accept", { token: token.trim() }, { org: false });
      await qc.invalidateQueries({ queryKey: ["me"] }); // the new membership first: only a member can switch
      s.switchOrg(r.id);
      nav("/");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Card title={t("invite.title")}>
      <form onSubmit={accept}>
        <TextInput label={t("invite.token")} value={token} onChange={(e) => setToken(e.target.value)} />
        {error ? <p className="error-text" role="alert">{error}</p> : null}
        <Button type="submit" variant="primary" busy={busy} disabled={!token.trim()}>{t("invite.accept")}</Button>
      </form>
    </Card>
  );
}
