import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { ApiError, get, getOrganization, onUnauthenticated, post, setOrganization } from "../api/client";
import type { Access, Me, Module, ModuleManifest, Organization } from "../api/types";

export interface Session {
  me: Me;
  orgId: string | null;
  organization: Organization | null;
  access: Access | null;
  modules: Module[];
  manifest: ModuleManifest | null;
  /** False until the manifest request settles: plugin pages are not known before that. */
  manifestReady: boolean;
  /** True if granted org-wide or in any department scope (the server decides per object). */
  can: (perm: string) => boolean;
  canOrgWide: (perm: string) => boolean;
  /** True in the own department, or with the permission organization-wide or in that department. */
  canInDepartment: (perm: string, departmentId: string) => boolean;
  moduleOn: (id: string) => boolean;
  hasRole: (role: string) => boolean;
  switchOrg: (id: string) => void;
  signOut: () => Promise<void>;
  refresh: () => Promise<void>;
}

const Ctx = createContext<Session | null>(null);

export type AuthState =
  | { status: "loading" }
  | { status: "anonymous"; expired: boolean }
  | { status: "ready"; session: Session };

export function useAuthState(): AuthState {
  const qc = useQueryClient();
  const [expired, setExpired] = useState(false);
  const [orgId, setOrgId] = useState<string | null>(getOrganization());

  const meQ = useQuery({
    queryKey: ["me"],
    queryFn: () => get<Me>("auth/me", undefined, { org: false }),
    retry: (n, e) => !(e instanceof ApiError && e.status === 401) && n < 2,
  });

  useEffect(() => onUnauthenticated(() => {
    if (qc.getQueryData(["me"])) setExpired(true);
    qc.setQueryData(["me"], null);
    qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" });
  }), [qc]);

  const memberships = meQ.data?.memberships ?? [];
  const effectiveOrg = memberships.some((m) => m.organization_id === orgId)
    ? orgId
    : memberships[0]?.organization_id ?? null;
  useEffect(() => {
    if (meQ.data && effectiveOrg !== getOrganization()) setOrganization(effectiveOrg);
  }, [meQ.data, effectiveOrg]);

  const enabled = !!meQ.data && !!effectiveOrg;
  const orgQ = useQuery({
    queryKey: ["org", effectiveOrg],
    queryFn: () => get<Organization>("organizations/current"), enabled,
  });
  const accessQ = useQuery({
    queryKey: ["access", effectiveOrg],
    queryFn: () => get<Access>("organizations/current/my-access"), enabled,
  });
  const modulesQ = useQuery({
    queryKey: ["modules", effectiveOrg], queryFn: () => get<Module[]>("modules"), enabled,
  });
  const manifestQ = useQuery({
    queryKey: ["modules", "manifest", effectiveOrg],
    queryFn: () => get<ModuleManifest>("modules/manifest").catch(() => null),
    enabled,
    retry: false,
  });

  const switchOrg = useCallback((id: string) => {
    setOrganization(id);
    setOrgId(id);
    qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" });
  }, [qc]);

  const signOut = useCallback(async () => {
    try {
      await post("auth/logout", undefined, { org: false });
    } finally {
      setExpired(false);
      qc.setQueryData(["me"], null);
      qc.clear();
    }
  }, [qc]);

  const refresh = useCallback(async () => {
    setExpired(false);
    await qc.invalidateQueries();
  }, [qc]);

  const access = accessQ.data ?? null;
  const session = useMemo<Session | null>(() => {
    if (!meQ.data) return null;
    const perms = new Set(access?.organization_permissions ?? []);
    const deptPerms = new Set((access?.department_permissions ?? []).flatMap((d) => d.permissions));
    const modules = modulesQ.data ?? [];
    const manifest = manifestQ.data ?? null;
    return {
      me: meQ.data, orgId: effectiveOrg, organization: orgQ.data ?? null, access, modules, manifest,
      manifestReady: !manifestQ.isPending,
      can: (p) => perms.has(p) || deptPerms.has(p),
      canOrgWide: (p) => perms.has(p),
      canInDepartment: (p, id) => access?.department_id === id || perms.has(p)
        || (access?.department_permissions ?? []).some((d) => d.department_id === id && d.permissions.includes(p)),
      moduleOn: (id) => modules.find((m) => m.id === id)?.enabled ?? false,
      hasRole: (r) => (access?.roles ?? []).some((x) => x.role === r),
      switchOrg, signOut, refresh,
    };
  }, [meQ.data, effectiveOrg, orgQ.data, access, modulesQ.data, manifestQ.data, manifestQ.isPending, switchOrg, signOut, refresh]);

  if (meQ.isPending) return { status: "loading" };
  if (!meQ.data) return { status: "anonymous", expired };
  if (enabled && (orgQ.isPending || accessQ.isPending || modulesQ.isPending)) return { status: "loading" };
  return { status: "ready", session: session! };
}

export function SessionProvider({ session, children }: { session: Session; children: ReactNode }) {
  return <Ctx.Provider value={session}>{children}</Ctx.Provider>;
}

export function useSession(): Session {
  const s = useContext(Ctx);
  if (!s) throw new Error("SessionProvider missing");
  return s;
}

/** Org time zone and currency, with safe fallbacks before an org exists. */
export function useOrgFormat() {
  const s = useSession();
  return {
    tz: s.organization?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone,
    currency: s.organization?.currency ?? "UAH",
  };
}
